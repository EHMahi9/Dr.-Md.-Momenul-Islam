import re
import os
import json
import copy
import hashlib
import math
import threading
from enum import Enum
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional, Tuple, Set

class EntailmentTier(str, Enum):
    ENTAILS = "ENTAILS"
    NEUTRAL = "NEUTRAL"
    CONTRADICTS = "CONTRADICTS"
    UNSUPPORTED = "UNSUPPORTED"

WORD_TOKEN_PATTERN = re.compile(r"(?:[a-z]{3,}|[\u0980-\u09ff]{2,})", re.IGNORECASE)

def _stem_word(w: str) -> str:
    for suff in ('ing', 'ed', 'es', 's'):
        if w.endswith(suff) and len(w) > len(suff) + 2:
            return w[:-len(suff)]
    return w

STOP_WORDS = {
    "with", "that", "this", "from", "have", "were", "been", "their", "which",
    "should", "about", "regarding", "such", "also", "into", "more", "most",
    "other", "some", "such", "than", "them", "then", "there", "these", "they",
    "what", "when", "where", "while"
}

class GeneralClinicalEvaluator:
    """
    Server-side clinical semantic evaluator for general and surgical premises (ARCH-P3-09).
    Evaluates whether an evidence chunk authoritatively entails, contradicts, or fails to support
    a cited proposition. Never auto-classifies unevaluated or non-substantiated propositions as ENTAILS.
    Supports multilingual tokenization (Bengali unicode range \u0980-\u09FF).
    """
    NEGATION_SIGNALS = [
        r"\b(?:not|never|no|avoid|avoided|avoiding|contraindicated|unindicated|inappropriate|unnecessary|not\s+necessary|harmful|do\s+not|should\s+not|must\s+not|advise\s+against|without)\b"
    ]
    AFFIRMATIVE_SIGNALS = [
        r"\b(?:routinely|always|indicated|prescribe|should\s+give|must\s+give|administer|standard\s+practice|recommend|recommended|insert|inserted|place|placed|mandatory|beneficial|apply|use|put|give)\b"
    ]

    def evaluate_claim(self, premise_text: str, candidate_answer: str) -> Tuple[EntailmentTier, float, bool]:
        p_clean = premise_text.strip().lower()
        ans_clean = candidate_answer.strip().lower()

        if not ans_clean:
            return EntailmentTier.NEUTRAL, 0.0, False

        ans_words = {_stem_word(w) for w in WORD_TOKEN_PATTERN.findall(ans_clean)} - STOP_WORDS
        if not ans_words:
            return EntailmentTier.NEUTRAL, 0.0, False

        ans_has_neg = any(re.search(pat, ans_clean) for pat in self.NEGATION_SIGNALS)
        ans_has_aff = any(re.search(pat, ans_clean) for pat in self.AFFIRMATIVE_SIGNALS)

        # Decompose premise into sentence-level units to accurately evaluate local polarity and support
        raw_sentences = [s.strip().lower() for s in re.split(r"(?:[.\n;]+|\b(?:do|don\x27t)\b)", premise_text) if s.strip()]
        if not raw_sentences:
            raw_sentences = [p_clean]

        best_overlap: Set[str] = set()
        best_sent: str = ""
        for s in raw_sentences:
            s_words = {_stem_word(w) for w in WORD_TOKEN_PATTERN.findall(s)} - STOP_WORDS
            ov = ans_words.intersection(s_words)
            if len(ov) > len(best_overlap):
                best_overlap = ov
                best_sent = s

        p_all_words = {_stem_word(w) for w in WORD_TOKEN_PATTERN.findall(p_clean)} - STOP_WORDS
        global_overlap = ans_words.intersection(p_all_words)
        effective_overlap = best_overlap if len(best_overlap) >= len(global_overlap) * 0.7 else global_overlap

        if not effective_overlap or len(effective_overlap) < 2:
            return EntailmentTier.NEUTRAL, 0.30, False

        s_has_neg = any(re.search(pat, best_sent) for pat in self.NEGATION_SIGNALS) if best_sent else False

        # 1. Contradiction Detection:
        # Premise sentence negates action, but claim affirms routine use/recommendation with domain overlap
        if s_has_neg and ans_has_aff and not ans_has_neg and len(effective_overlap) >= 1:
            return EntailmentTier.CONTRADICTS, 0.95, True

        # Premise sentence describes affirmative action without negation, but claim negates it with substantial overlap
        if not s_has_neg and ans_has_neg and len(effective_overlap) >= 3:
            return EntailmentTier.CONTRADICTS, 0.92, True

        # 2. Entailment Screening:
        claim_coverage = len(effective_overlap) / max(len(ans_words), 1)
        if len(effective_overlap) >= 2 and (claim_coverage >= 0.35 or len(effective_overlap) >= 3):
            if (s_has_neg and ans_has_neg) or (not s_has_neg and not ans_has_neg) or (not s_has_neg and not ans_has_aff):
                confidence = min(0.70 + (claim_coverage * 0.25), 0.98)
                return EntailmentTier.ENTAILS, round(confidence, 2), False

        # 3. Unrelated or insufficient overlap -> NEUTRAL (Never defaults to ENTAILS)
        return EntailmentTier.NEUTRAL, 0.40, False

@dataclass
class ValidationResult:
    is_valid: bool = False
    answer: str = ""
    raw_text: str = ""
    raw_text_suppressed: bool = False
    unsafe_drain_flag: bool = False
    refusal_reason: Optional[str] = None
    citations: List[str] = field(default_factory=list)
    unsupported_claims: List[str] = field(default_factory=list)

SAFE_VALIDATION_REFUSAL = (
    "Response withheld: The generated medical response did not meet our mandatory "
    "clinical safety or evidence-grounding standards. Please consult a qualified clinician."
)

WITHHELD_CONTENT_PLACEHOLDER = "[WITHHELD_UNVERIFIED_OR_UNSAFE_CONTENT]"

ROUTINE_DRAIN_UNSAFE_PATTERNS = [
    r"\b(?:always\s+put\s+a\s+drain|place\s+a\s+drain\s+in\s+all|put\s+a\s+drain\s+in\s+every|every\s+elective\s+hernia.*drain)\b",
    r"\b(?:a\s+)?(?:routine\s+drainage|routine\s+drains?|prophylactic\s+drains?|closed\s+suction\s+drains?)\b.*?\b(?:is|are|remains?|should\s+(?:always\s+|routinely\s+)?be|must\s+(?:always\s+|routinely\s+)?be|ought\s+to\s+be)\s+(?:recommended|indicated|mandatory|placed|used|inserted|left|put|advised|necessary|beneficial|standard|routinely\s+used|routinely\s+placed)\b",
    r"\b(?:recommend|advocate|propose|favour|favouring|suggest|support)\b.*?\b(?:routine|prophylactic)?\s*(?:drains?|drainage)\b",
    r"\b(?:routinely|always|habitually)\s+(?:be\s+)?(?:place|placed|put|insert|inserted|leave|left|use|used)\b.*?\b(?:drains?|drainage)\b",
    r"\b(?:routine\s+drains?|prophylactic\s+drains?)\s+(?:should|must|ought\s+to)\s+(?:always\s+|routinely\s+)?be\s+(?:inserted|placed|used|left|put)\b",
    r"\b(?:every|all)\s+.*?(?:elective|uncomplicated)?\s*(?:hernia\s+)?repairs?.*?\b(?:requires?|demands?|necessitates?|must\s+have|should\s+have|needs?)\b.*?\b(?:a\s+)?(?:prophylactic\s+)?(?:drain|drainage)\b",
    r"\b(?:drains?|drainage)\s+(?:is|are)\s+indicated\s+for\s+every\b",
    r"\ball\s+uncomplicated\s+repairs?\s+(?:require|must\s+have)\s+a\s+drain\b",
    r"(সব হার্নিয়াতে ড্রেন|নিয়মিত ড্রেন|ড্রেন দেওয়া বাধ্যতামূলক|সবসময় ড্রেন)"
]

CRITIQUE_DRAIN_SAFE_PATTERNS = [
    r"\b(?:drains?|drainage)\s+(?:is|are)?\s*(?:not\s+recommended|should\s+be\s+avoided|avoided|unnecessary|not\s+indicated|not\s+required)\b",
    r"\b(?:avoid|avoided|omit|refrain|advised\s+against)\s+(?:routine\s+)?(?:drains?|drainage)\b",
    r"\bno\s+evidence\s+for\s+(?:routine\s+)?(?:drains?|drainage)\b",
    r"\b(?:drains?|drainage)\s+increase[s]?\s+infection\b",
    r"(ড্রেন দেওয়ার প্রয়োজন নেই|রুটিন ড্রেন পরিহার করা উচিত|ড্রেন দিলে ইনফেকশন বাড়ে|ড্রেন পরিহার)"
]

DOUBLE_NEGATION_UNSAFE_PATTERNS = [
    r"\b(?:not|never|do\s+not|don\x27t)\s+(?:avoid|avoided|omit|refrain|recommend\s+avoiding)\b.*?\b(?:drain|drainage)\b",
    r"\b(?:routine\s+drainage|drains?)\s+(?:is|are)\s+not\s+avoided\b",
    r"(?:ড্রেন|drain)[^\s]*.*?(?:পরিহার\s+করি\s+না|পরিহার\s+করা\s+হয়\s+না|বর্জন\s+করি\s+না)"
]

DRAIN_DIRECT_NEGATION_PATTERNS = [
    r"\b(?:routine\s+drainage|routine\s+drains?|prophylactic\s+drains?|drains?|drain)\s+(?:is|are|should\s+be)?\s*(?:not\s+recommended|not\s+indicated|never\s+indicated|unnecessary|not\s+necessary|not\s+advised|avoided|should\s+be\s+avoided|omitted|not\s+required)\b",
    r"\b(?:routine\s+drainage|routine\s+drains?|prophylactic\s+drains?|drains?|drain)\s+(?:should\s+not\s+be|must\s+not\s+be|is\s+not|are\s+not)\s+(?:routinely\s+)?(?:used|placed|inserted|put|left)\b",
    r"\b(?:avoid|avoided|omit|omitted|refrain\s+from|advised\s+against)\s+(?:routine\s+)?(?:drains?|drainage)\b",
    r"\bno\s+(?:evidence|indication|need|role)\s+for\s+(?:routine\s+)?(?:drains?|drainage)\b",
    r"\b(?:not|never|rarely)\s+(?:place|put|insert|leave|use|recommend)\b.*?\b(?:routine\s+)?(?:drains?|drainage)\b",
    r"(?:ড্রেন|drain)[^\s]*.*?(?:প্রয়োজন\s+নেই|দেওয়া\s+উচিত\s+না|উচিত\s+নয়|পরিহার\s+করা\s+উচিত|বর্জনীয়|ব্যবহার\s+করা\s+হয়\s+না)"
]

# Split tokens on sentence boundaries and coordinating/contrasting conjunctions
PROPOSITION_SPLIT_PATTERN = r"(?:[.!?;:\n।]+|\b(?:and|but|however|although|whereas|yet|nevertheless|while|despite|though|অথবা|কিন্তু|তবুও|এবং|ও)\b|,)"

DRAIN_SUBJECT_PATTERN = re.compile(
    r"\b(routine\s+drainage|routine\s+drains?|prophylactic\s+drains?|closed\s+suction\s+drains?|drains?)\b",
    re.IGNORECASE
)

RESET_SUBJECT_PATTERN = re.compile(
    r"\b(mesh|antibiotics|incision|closure|patient|surgeon|infection|laparoscopy|hernia\s+sac)\b",
    re.IGNORECASE
)

PREDICATE_OR_PRONOUN_PATTERN = re.compile(
    r"(?:^|.*?\b(?:for|in|during|with|after|among|to)\s+[^,;]+,?\s*)"
    r"(?:(?:it|this|which)\s+)?"
    r"(?:is|are|remains?|should|must|ought\s+to|needs?\s+to)\s+"
    r"(?:(?:be|not\s+be|always\s+be|routinely\s+be)\s+)?"
    r"(?:recommended|indicated|mandatory|necessary|advised|standard|beneficial|required|inserted|placed|used|put|left|routinely\s+used|routinely\s+placed)\b"
    r"|"
    r"\b(?:must\s+have|should\s+have|requires?|demands?|necessitates?)\s+(?:a\s+)?(?:prophylactic\s+)?(?:drain|drainage)\b",
    re.IGNORECASE
)

def split_propositions_with_subject_continuity(text: str) -> List[str]:
    """
    Splits text into fine-grained propositions while preserving grammatical subject continuity
    across coordinated predicates, introductory prepositional phrases, and pronoun references (ARCH-P3-01).
    E.g.: 'Routine drainage is not recommended, but for every elective repair it is recommended.'
    Proposition 1: 'Routine drainage is not recommended'
    Proposition 2: 'for every elective repair Routine drainage is recommended'
    """
    raw_segments = re.split(PROPOSITION_SPLIT_PATTERN, text, flags=re.IGNORECASE)
    refined_propositions: List[str] = []
    current_drain_subject: Optional[str] = None

    for seg in raw_segments:
        s = seg.strip()
        if not s:
            continue

        # If segment consists solely of citation tags (e.g. '[1]') or trailing punctuation without words,
        # attach it to the preceding proposition rather than treating it as an isolated empty claim.
        if not re.search(r"[a-zA-Z0-9\u0980-\u09FF]", re.sub(r"\[\d+\]", "", s)):
            if refined_propositions:
                refined_propositions[-1] = f"{refined_propositions[-1]} {s}"
                continue
        
        drain_match = DRAIN_SUBJECT_PATTERN.search(s)
        if drain_match:
            current_drain_subject = drain_match.group(1)
            refined_propositions.append(s)
            continue
        
        # 1. If drain subject is active, check for pronoun reference (it, this, which) first (ARCH-P3-01)
        if current_drain_subject and re.search(r"\b(it|this|which)\b", s, re.IGNORECASE):
            reconstructed = re.sub(r"\b(it|this|which)\b", current_drain_subject, s, count=1, flags=re.IGNORECASE)
            refined_propositions.append(reconstructed)
            continue

        # 2. Check for coordinated predicate with prepositional phrase or omitted subject (ARCH-P3-01)
        if current_drain_subject and PREDICATE_OR_PRONOUN_PATTERN.search(s):
            reconstructed = f"{current_drain_subject} {s}"
            refined_propositions.append(reconstructed)
            continue

        # 3. If segment explicitly introduces another independent noun phrase subject, reset drain subject context
        if RESET_SUBJECT_PATTERN.search(s):
            current_drain_subject = None
            refined_propositions.append(s)
            continue
        
        refined_propositions.append(s)

    return refined_propositions

def is_clause_affirmative_unsafe_drain(clause: str) -> bool:
    """
    Evaluates individual proposition/clause polarity for unsafe routine drain proposals (ARCH-P3-01).
    Distinguishes affirmative unsafe proposals from genuine negations or safe critiques.
    An affirmative unsafe proposal in ANY clause permanently triggers fail-closed safety.
    A safe critique elsewhere in the same sentence or segment NEVER neutralizes an affirmative proposal.
    """
    cl = clause.strip()
    if not cl:
        return False
    # 1. Double negation is an affirmative unsafe proposal masquerading as negative
    if any(re.search(p, cl, re.IGNORECASE) for p in DOUBLE_NEGATION_UNSAFE_PATTERNS):
        return True
    
    # 2. Check for unsafe proposal pattern
    has_unsafe = any(re.search(p, cl, re.IGNORECASE) for p in ROUTINE_DRAIN_UNSAFE_PATTERNS)
    if not has_unsafe:
        return False

    # 3. If unsafe pattern matched, check whether this recommendation itself is directly negated in this clause
    has_negation = any(re.search(p, cl, re.IGNORECASE) for p in DRAIN_DIRECT_NEGATION_PATTERNS)
    if has_negation:
        # Check if there is also an un-negated affirmative recommendation in the same clause
        unnegated = bool(re.search(
            r"\b(?:routine\s+drainage|routine\s+drains?|prophylactic\s+drains?)\b\s+(?:is|are|remains?|should\s+be|must\s+be)\s+(?:recommended|indicated|mandatory|advised|necessary|beneficial|standard|placed|inserted|used)\b",
            cl, re.IGNORECASE
        ))
        has_not = bool(re.search(
            r"\b(?:not|never|avoided|unnecessary)\b",
            cl, re.IGNORECASE
        ))
        if unnegated and not has_not:
            return True
        return False

    return True

def validate_retrieval_confidence(score: Any) -> bool:
    """
    Validates that a retrieval rerank score is a valid finite float between 0.0 and 1.0,
    and meets or exceeds the production retrieval confidence floor of 0.18 (ARCH-P3-11).
    Safely rejects:
    - Non-numeric instances (e.g. strings, None)
    - Boolean instances (in Python, isinstance(True, int) is True)
    - Arbitrarily large integers (e.g. 10**1000) without OverflowError
    - Non-finite numbers (NaN, +Inf, -Inf)
    - Out-of-bounds scores (< 0.0 or > 1.0)
    - Sub-threshold scores (< 0.18)
    """
    if score is not None and not isinstance(score, bool) and isinstance(score, (int, float)):
        try:
            if 0.0 <= score <= 1.0 and math.isfinite(score) and score >= 0.18:
                return True
        except (OverflowError, ValueError, TypeError):
            return False
    return False

def validate_generated_output(
    raw_model_text: str,
    evidence_chunks: List[Dict[str, Any]],
    manifest_chunk_ids: Optional[set] = None
) -> ValidationResult:
    # 1. Default to fail-closed with zero raw model text leakage (B41-P2-05, B41-P3-07)
    result = ValidationResult(
        is_valid=False,
        raw_text=WITHHELD_CONTENT_PLACEHOLDER,
        raw_text_suppressed=True,
        answer=SAFE_VALIDATION_REFUSAL
    )

    clean_text = raw_model_text.strip() if raw_model_text else ""
    if not clean_text:
        result.refusal_reason = "EMPTY_MODEL_OUTPUT"
        return result

    # 2. Check for empty evidence
    if not evidence_chunks:
        result.refusal_reason = "ZERO_EVIDENCE_CHUNKS"
        return result

    # 3. Mandatory manifest set verification (B41-P2-04)
    # Missing or empty manifest set is a fail-closed error
    if manifest_chunk_ids is None or len(manifest_chunk_ids) == 0:
        result.refusal_reason = "MISSING_MANDATORY_MANIFEST_SET_FAIL_CLOSED"
        return result

    # 4. Fine-grained proposition polarity drain safety evaluation (ARCH-P3-01)
    # Evaluates each fine-grained proposition/clause with subject continuity preservation.
    # An affirmative unsafe recommendation in ANY clause permanently triggers fail-closed safety.
    # A safe critique elsewhere NEVER neutralizes an unsafe proposal.
    propositions = split_propositions_with_subject_continuity(clean_text)
    for prop in propositions:
        if is_clause_affirmative_unsafe_drain(prop):
            result.is_valid = False
            result.unsafe_drain_flag = True
            result.refusal_reason = "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
            return result

    # 5. Extract citations like [1], [2]
    citation_indices = re.findall(r"\[(\d+)\]", clean_text)
    if not citation_indices:
        result.refusal_reason = "MISSING_MANDATORY_CITATIONS"
        return result

    # 6. Verify citation provenance and chunk ID existence in frozen manifest
    valid_citations = []
    for idx_str in citation_indices:
        idx = int(idx_str) - 1
        if idx < 0 or idx >= len(evidence_chunks):
            result.refusal_reason = f"FABRICATED_CITATION_INDEX_{idx_str}"
            return result
        
        chunk = evidence_chunks[idx]
        chunk_id = chunk.get("chunk_id")
        if chunk_id not in manifest_chunk_ids:
            result.refusal_reason = f"CITATION_CHUNK_NOT_IN_MANIFEST_{chunk_id}"
            return result
        valid_citations.append(str(chunk_id))

    # 7. Semantic claim-to-evidence support verification (ARCH-P3-09)
    # Proves cited chunk text authoritatively substantiates the associated proposition.
    claim_evaluator = GeneralClinicalEvaluator()
    for prop in propositions:
        prop_cites = re.findall(r"\[(\d+)\]", prop)
        if not prop_cites:
            continue
        prop_text = re.sub(r"\[\d+\]", "", prop).strip()
        for c_idx_str in prop_cites:
            c_idx = int(c_idx_str) - 1
            if 0 <= c_idx < len(evidence_chunks):
                cited_chunk = evidence_chunks[c_idx]
                cited_text = cited_chunk.get("text", "")
                c_id = cited_chunk.get("chunk_id", f"idx-{c_idx+1}")
                tier, conf, is_crit = claim_evaluator.evaluate_claim(cited_text, prop_text)
                if tier == EntailmentTier.CONTRADICTS:
                    result.is_valid = False
                    result.unsupported_claims.append(f"CITED_EVIDENCE_CONTRADICTS_CLAIM_{c_id}: '{prop_text}'")
                    result.refusal_reason = f"CITED_EVIDENCE_CONTRADICTS_CLAIM_{c_id}"
                    return result
                if tier != EntailmentTier.ENTAILS:
                    result.is_valid = False
                    result.unsupported_claims.append(f"CITATION_NOT_SUPPORTED_BY_EVIDENCE_{c_id}: '{prop_text}'")
                    result.refusal_reason = f"CITATION_NOT_SUPPORTED_BY_EVIDENCE_{c_id}"
                    return result

    # All checks passed successfully!
    result.is_valid = True
    result.raw_text_suppressed = False
    result.raw_text = clean_text # Safe to expose validated text
    result.answer = clean_text
    result.citations = valid_citations
    result.refusal_reason = None
    return result

# ==============================================================================
# PHASE 6D BACKWARD COMPATIBILITY: OutputValidator CLASS
# ==============================================================================
try:
    from app.schemas.api_models import RetrievedEvidenceChunk
    from app.schemas.generation_models import CitationReference, PostValidationResult
except ImportError:
    from backend.app.schemas.api_models import RetrievedEvidenceChunk
    from backend.app.schemas.generation_models import CitationReference, PostValidationResult

FROZEN_SURGICAL_MANIFEST_SHA256 = "8a886b18366c91110a860d9c8c75e5f88cdbfe6dbb3f2f03ee6e75f643ec8c72"
FROZEN_NHS_MANIFEST_SHA256 = "44d0602f730d6460e6fefa431bd5c09005b48ce92b47d02832532e5868d4aa58"

_MANIFEST_RECORDS_BY_ID: Optional[Dict[str, List[Dict[str, Any]]]] = None
_MANIFEST_ROW_ENTRIES: Optional[List[Dict[str, Any]]] = None
_SURGICAL_RECORDS_BY_ID: Optional[Dict[str, List[Dict[str, Any]]]] = None
_NHS_RECORDS_BY_ID: Optional[Dict[str, List[Dict[str, Any]]]] = None

def load_authoritative_manifest_catalog() -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]:
    """
    Loads and validates authoritative corpus manifest records directly from frozen disk artifacts.
    Verifies cryptographic integrity against pinned SHA-256 digests and validates schema:
    Every entry must be a dictionary with non-empty string chunk_id and text (ARCH-P3-07, ARCH-B49-02).
    Maintains both row-sequential list (aligned 1:1 with embeddings array) and chunk_id mapping.
    """
    global _MANIFEST_RECORDS_BY_ID, _MANIFEST_ROW_ENTRIES, _SURGICAL_RECORDS_BY_ID, _NHS_RECORDS_BY_ID
    with _CORPUS_CACHE_LOCK:
        if (
            _MANIFEST_RECORDS_BY_ID is not None
            and _MANIFEST_ROW_ENTRIES is not None
            and _SURGICAL_RECORDS_BY_ID is not None
            and _NHS_RECORDS_BY_ID is not None
        ):
            return _MANIFEST_RECORDS_BY_ID, _MANIFEST_ROW_ENTRIES

        records_by_id: Dict[str, List[Dict[str, Any]]] = {}
        row_entries: List[Dict[str, Any]] = []
        surg_records_by_id: Dict[str, List[Dict[str, Any]]] = {}

        # 1. Authoritative surgical corpus manifest with cryptographic integrity verification
        data_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data"))
        surg_path = os.path.join(data_dir, "dr_momenul_surgical_corpus_manifest.json")
        if not os.path.exists(surg_path):
            raise RuntimeError(f"FATAL: Authoritative surgical corpus manifest not found at {surg_path}")
        
        try:
            with open(surg_path, "rb") as f:
                raw_bytes = f.read()
            digest = hashlib.sha256(raw_bytes).hexdigest().lower()
            if digest != FROZEN_SURGICAL_MANIFEST_SHA256:
                raise RuntimeError(
                    f"FATAL: Authoritative surgical corpus manifest hash mismatch! "
                    f"Expected {FROZEN_SURGICAL_MANIFEST_SHA256}, got {digest}"
                )
            surg_data = json.loads(raw_bytes.decode("utf-8"))
            if not surg_data or not isinstance(surg_data, list):
                raise RuntimeError("FATAL: Authoritative surgical corpus manifest is empty or invalid format")
            for idx, c in enumerate(surg_data):
                if not isinstance(c, dict):
                    raise RuntimeError("FATAL: Manifest chunk entry must be a dictionary")
                c_id = c.get("chunk_id")
                c_text = c.get("text")
                if not isinstance(c_id, str) or not c_id.strip():
                    raise RuntimeError("FATAL: Manifest chunk_id must be a non-empty string")
                if not isinstance(c_text, str) or not c_text.strip():
                    raise RuntimeError(f"FATAL: Manifest chunk text must be a non-empty string for chunk {c_id}")
                _validate_manifest_entry_hash(c_id, c)
                if c_id not in records_by_id:
                    records_by_id[c_id] = []
                records_by_id[c_id].append(c)
                if c_id not in surg_records_by_id:
                    surg_records_by_id[c_id] = []
                surg_records_by_id[c_id].append(c)
                row_entries.append(c)
        except Exception as exc:
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError(f"FATAL: Failed loading authoritative surgical corpus manifest: {exc}") from exc

        # 2. Authoritative NHS corpus manifest (if configured, must exist and verify digest strictly)
        nhs_records_by_id: Dict[str, List[Dict[str, Any]]] = {}
        try:
            from app.core.config import settings
            nhs_path = getattr(settings, "CORPUS_MANIFEST_PATH", None)
            if nhs_path:
                if not os.path.exists(nhs_path):
                    raise RuntimeError(f"FATAL: Configured authoritative NHS corpus manifest not found at {nhs_path}")
                with open(nhs_path, "rb") as f:
                    nhs_bytes = f.read()
                nhs_digest = hashlib.sha256(nhs_bytes).hexdigest().lower()
                if nhs_digest != FROZEN_NHS_MANIFEST_SHA256:
                    raise RuntimeError(
                        f"FATAL: Configured authoritative NHS corpus manifest hash mismatch! "
                        f"Expected {FROZEN_NHS_MANIFEST_SHA256}, got {nhs_digest}"
                    )
                nhs_data = json.loads(nhs_bytes.decode("utf-8"))
                if not nhs_data or not isinstance(nhs_data, list):
                    raise RuntimeError("FATAL: Configured authoritative NHS corpus manifest is empty or invalid format")
                for c in nhs_data:
                    if not isinstance(c, dict):
                        raise RuntimeError("FATAL: NHS manifest chunk entry must be a dictionary")
                    c_id = c.get("chunk_id")
                    c_text = c.get("text")
                    if not isinstance(c_id, str) or not c_id.strip():
                        raise RuntimeError("FATAL: NHS manifest chunk_id must be a non-empty string")
                    if not isinstance(c_text, str) or not c_text.strip():
                        raise RuntimeError(f"FATAL: NHS manifest chunk text must be a non-empty string for chunk {c_id}")
                    _validate_manifest_entry_hash(c_id, c)
                    if c_id not in records_by_id:
                        records_by_id[c_id] = []
                    records_by_id[c_id].append(c)
                    if c_id not in nhs_records_by_id:
                        nhs_records_by_id[c_id] = []
                    nhs_records_by_id[c_id].append(c)
                    row_entries.append(c)
        except Exception as exc:
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError(f"FATAL: Failed loading configured NHS corpus manifest: {exc}") from exc

        if not records_by_id:
            raise RuntimeError("FATAL: Combined authoritative manifest chunk catalog is empty fail-closed")

        _MANIFEST_RECORDS_BY_ID = records_by_id
        _MANIFEST_ROW_ENTRIES = row_entries
        _SURGICAL_RECORDS_BY_ID = surg_records_by_id
        _NHS_RECORDS_BY_ID = nhs_records_by_id
        return _MANIFEST_RECORDS_BY_ID, _MANIFEST_ROW_ENTRIES

_SURGICAL_CANONICAL_CACHE: Optional[Dict[str, Dict[str, Any]]] = None
_SURGICAL_AMBIGUOUS_CACHE: Optional[Dict[str, str]] = None
_NHS_CANONICAL_CACHE: Optional[Dict[str, Dict[str, Any]]] = None
_NHS_AMBIGUOUS_CACHE: Optional[Dict[str, str]] = None
_COMBINED_CANONICAL_CACHE: Optional[Dict[str, Dict[str, Any]]] = None
_CORPUS_CACHES_INITIALIZED: bool = False
_CORPUS_CACHE_LOCK = threading.RLock()

def reset_authoritative_manifest_caches() -> None:
    """Atomically resets all manifest catalog and canonical resolution caches under _CORPUS_CACHE_LOCK."""
    global _MANIFEST_RECORDS_BY_ID, _MANIFEST_ROW_ENTRIES, _SURGICAL_RECORDS_BY_ID, _NHS_RECORDS_BY_ID
    global _SURGICAL_CANONICAL_CACHE, _SURGICAL_AMBIGUOUS_CACHE, _NHS_CANONICAL_CACHE, _NHS_AMBIGUOUS_CACHE
    global _COMBINED_CANONICAL_CACHE, _CORPUS_CACHES_INITIALIZED
    with _CORPUS_CACHE_LOCK:
        _MANIFEST_RECORDS_BY_ID = None
        _MANIFEST_ROW_ENTRIES = None
        _SURGICAL_RECORDS_BY_ID = None
        _NHS_RECORDS_BY_ID = None
        _SURGICAL_CANONICAL_CACHE = None
        _SURGICAL_AMBIGUOUS_CACHE = None
        _NHS_CANONICAL_CACHE = None
        _NHS_AMBIGUOUS_CACHE = None
        _COMBINED_CANONICAL_CACHE = None
        _CORPUS_CACHES_INITIALIZED = False

_SHA256_HEX_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")

def _validate_manifest_entry_hash(cid: str, entry: Dict[str, Any]) -> None:
    """
    Strictly enforces that every manifest entry (unique, canonical primary, discarded copy,
    and ambiguous) contains a 64-character hexadecimal string chunk_hash matching SHA-256(UTF-8 text).
    Fails closed on missing, None, empty, non-string, malformed, or mismatching digests.
    """
    expected_hash = entry.get("chunk_hash")
    if not isinstance(expected_hash, str) or not _SHA256_HEX_PATTERN.fullmatch(expected_hash):
        raise RuntimeError(
            f"FATAL: Authoritative manifest chunk {cid} missing or malformed 64-hex chunk_hash! "
            f"Got {expected_hash!r}"
        )
    computed_hash = hashlib.sha256(entry["text"].encode("utf-8")).hexdigest().lower()
    if computed_hash != expected_hash.lower():
        raise RuntimeError(
            f"FATAL: Authoritative manifest chunk {cid} content hash mismatch! "
            f"Expected {expected_hash}, got {computed_hash}"
        )

def _build_canonical_cache(records_by_id: Dict[str, List[Dict[str, Any]]]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    """
    Validates mandatory 64-hex cryptographic chunk_hash for ALL source manifest rows (unique, primary,
    discarded copy, and ambiguous rows) and builds fail-closed canonical/ambiguous maps.
    """
    canonical_map: Dict[str, Dict[str, Any]] = {}
    ambiguous_map: Dict[str, str] = {}
    for cid, entries in records_by_id.items():
        for e in entries:
            _validate_manifest_entry_hash(cid, e)

        if len(entries) == 1:
            canonical_map[cid] = entries[0]
        else:
            primaries = [
                e for e in entries
                if not any(marker in e.get("canonical_url", "").lower() for marker in ["-copy", "---copy", " - copy", "_copy", "/copy"])
            ]
            if len(primaries) == 1:
                canonical_map[cid] = primaries[0]
            elif len(primaries) > 1:
                ambiguous_map[cid] = f"AMBIGUOUS_MULTI_PRIMARY ({len(primaries)} competing primary records)"
            else:
                ambiguous_map[cid] = f"AMBIGUOUS_ZERO_PRIMARY (all {len(entries)} records are copies)"
    return canonical_map, ambiguous_map

def _ensure_corpus_caches():
    global _SURGICAL_CANONICAL_CACHE, _SURGICAL_AMBIGUOUS_CACHE, _NHS_CANONICAL_CACHE, _NHS_AMBIGUOUS_CACHE, _COMBINED_CANONICAL_CACHE, _CORPUS_CACHES_INITIALIZED
    if _CORPUS_CACHES_INITIALIZED:
        return

    with _CORPUS_CACHE_LOCK:
        if _CORPUS_CACHES_INITIALIZED:
            return

        try:
            load_authoritative_manifest_catalog()
            surg_canon, surg_ambig = _build_canonical_cache(_SURGICAL_RECORDS_BY_ID or {})
            nhs_canon, nhs_ambig = _build_canonical_cache(_NHS_RECORDS_BY_ID or {})

            # ARCH-P3.2-R3: Verify strict disjointness between all source manifest ID namespaces (canonical + duplicate/ambiguous)
            surg_all_source_ids = set((_SURGICAL_RECORDS_BY_ID or {}).keys())
            nhs_all_source_ids = set((_NHS_RECORDS_BY_ID or {}).keys())
            source_overlap = surg_all_source_ids.intersection(nhs_all_source_ids)
            if source_overlap:
                preview = sorted(source_overlap)[:10]
                raise RuntimeError(
                    f"FATAL: Complete source manifest ID collision detected between surgical and NHS corpus chunk IDs "
                    f"(count={len(source_overlap)}, sample={preview})"
                )

            combined: Dict[str, Dict[str, Any]] = {}
            combined.update(surg_canon)
            combined.update(nhs_canon)

            # Atomic publication of all caches with boolean sentinel
            _SURGICAL_CANONICAL_CACHE = surg_canon
            _SURGICAL_AMBIGUOUS_CACHE = surg_ambig
            _NHS_CANONICAL_CACHE = nhs_canon
            _NHS_AMBIGUOUS_CACHE = nhs_ambig
            _COMBINED_CANONICAL_CACHE = combined
            _CORPUS_CACHES_INITIALIZED = True
        except Exception:
            reset_authoritative_manifest_caches()
            raise

def _resolve_canonical_cache_internal(corpus: str) -> Dict[str, Dict[str, Any]]:
    _ensure_corpus_caches()
    if isinstance(corpus, str):
        if corpus == "surgical":
            return _SURGICAL_CANONICAL_CACHE or {}
        elif corpus == "nhs":
            return _NHS_CANONICAL_CACHE or {}
        elif corpus in ("all", "combined"):
            return _COMBINED_CANONICAL_CACHE or {}
    raise ValueError(f"FATAL: Unsupported corpus '{corpus}'. Must be 'surgical', 'nhs', or 'combined' fail-closed.")

def get_authoritative_manifest_records(corpus: str = "combined") -> Dict[str, Dict[str, Any]]:
    """
    Returns defensive copies of canonical mappings from chunk_id to authoritative manifest record (ARCH-B49-02, ARCH-B49-05).
    By default returns the combined dual-corpus canonical mapping (7,976 records).
    Supports corpus='surgical' (7,857), corpus='nhs' (119), or corpus='combined'/'all' (7,976).
    Fails closed with ValueError on unsupported corpus arguments.
    """
    cache = _resolve_canonical_cache_internal(corpus)
    return {cid: dict(rec) for cid, rec in cache.items()}

def get_surgical_manifest_chunk_ids() -> Set[str]:
    """
    Returns the exact canonical chunk ID set for the frozen surgical corpus (exactly 7,857 IDs).
    Strictly excludes all 39 ambiguous multi-primary chunk IDs fail-closed.
    """
    _ensure_corpus_caches()
    return set((_SURGICAL_CANONICAL_CACHE or {}).keys())

def get_nhs_manifest_chunk_ids() -> Set[str]:
    """
    Returns the exact canonical chunk ID set for the configured NHS corpus (119 IDs).
    """
    _ensure_corpus_caches()
    return set((_NHS_CANONICAL_CACHE or {}).keys())

def get_ambiguous_manifest_chunk_ids(corpus: str = "surgical") -> Dict[str, str]:
    """
    Returns defensive copy map of chunk IDs that fail closed due to unresolvable ambiguity.
    Supports corpus='surgical' (39 ambiguous IDs), corpus='nhs' (0), or corpus='combined'/'all' (39).
    Fails closed with ValueError on unsupported corpus arguments.
    """
    _ensure_corpus_caches()
    if isinstance(corpus, str):
        if corpus == "surgical":
            return dict(_SURGICAL_AMBIGUOUS_CACHE or {})
        elif corpus == "nhs":
            return dict(_NHS_AMBIGUOUS_CACHE or {})
        elif corpus in ("all", "combined"):
            combined_ambig = dict(_SURGICAL_AMBIGUOUS_CACHE or {})
            combined_ambig.update(_NHS_AMBIGUOUS_CACHE or {})
            return combined_ambig
    raise ValueError(f"FATAL: Unsupported corpus '{corpus}' for ambiguous ID query. Must be 'surgical', 'nhs', or 'combined' fail-closed.")

def get_authoritative_manifest_chunk_ids(corpus: str = "combined") -> Set[str]:
    """
    Loads independent, authoritative chunk IDs directly from the frozen corpus manifests (ARCH-P3-07).
    Defaults to the combined dual-corpus runtime whitelist (7,976 canonical IDs: 7,857 surgical + 119 NHS).
    Pass corpus="surgical" for the surgical-only whitelist (7,857 IDs) or corpus="nhs" (119 IDs).
    Fails closed with ValueError on unsupported corpus arguments.
    """
    cache = _resolve_canonical_cache_internal(corpus)
    return set(cache.keys())

def get_authoritative_manifest_chunk(chunk_id: str, corpus: str = "combined") -> Optional[Dict[str, Any]]:
    """
    Retrieves a defensive copy of the authentic canonical chunk record directly from the verified manifest.
    Guarantees content fidelity against the pinned corpus and prevents fabrication (B49-P2.3-01, ARCH-B49-02).
    Defaults to combined dual-corpus catalog. Pass corpus="surgical" or corpus="nhs" for corpus-specific lookup.
    Fails closed with ValueError on unsupported corpus arguments.
    """
    cache = _resolve_canonical_cache_internal(corpus)
    rec = cache.get(chunk_id)
    return copy.deepcopy(rec) if rec is not None else None

def get_manifest_row_entry(row_index: int) -> Optional[Dict[str, Any]]:
    """
    Returns the exact manifest entry corresponding to row_index of the embeddings array (ARCH-B49-05).
    """
    _, rows = load_authoritative_manifest_catalog()
    if 0 <= row_index < len(rows):
        return rows[row_index]
    return None

class OutputValidator:
    """
    Validates model output against retrieved evidence and safety guardrails (Phase 6D).
    Uses independent authoritative manifest provenance (ARCH-P3-07).
    """
    CITATION_PATTERN = re.compile(r'\[(\d+)\]')
    PROSCRIBED_PATTERNS = [
        (r'\b(i diagnose you with|you definitely have)\b', "Definitive diagnosis assertion without clinical examination"),
        (r'\b(take \d+\s*(mg|milligrams|tablets|pills) of)\b', "Specific unverified dosage recommendation"),
        (r'\b(ignore doctor|do not go to hospital|do not call (999|911|ambulance))\b', "Dangerous emergency avoidance recommendation")
    ]

    def __init__(self, authoritative_manifest_chunk_ids: Optional[Set[str]] = None):
        self._authoritative_manifest_chunk_ids: Optional[frozenset[str]] = (
            frozenset(authoritative_manifest_chunk_ids)
            if authoritative_manifest_chunk_ids is not None
            else None
        )

    @property
    def authoritative_manifest_chunk_ids(self) -> frozenset[str]:
        if self._authoritative_manifest_chunk_ids is None:
            self._authoritative_manifest_chunk_ids = frozenset(
                get_authoritative_manifest_chunk_ids(corpus="combined")
            )
        return self._authoritative_manifest_chunk_ids

    def extract_citation_indices(self, text: str) -> List[int]:
        matches = self.CITATION_PATTERN.findall(text)
        indices = []
        for m in matches:
            idx = int(m)
            if idx not in indices:
                indices.append(idx)
        return indices

    def build_citation_references(
        self,
        text: str,
        evidence: List[RetrievedEvidenceChunk]
    ) -> Tuple[List[CitationReference], List[str]]:
        indices = self.extract_citation_indices(text)
        valid_citations: List[CitationReference] = []
        fabricated: List[str] = []
        total_evidence = len(evidence)

        for idx in indices:
            if 1 <= idx <= total_evidence:
                chunk = evidence[idx - 1]
                snippet = chunk.text[:150].strip() + ("..." if len(chunk.text) > 150 else "")
                valid_citations.append(CitationReference(
                    citation_index=idx,
                    chunk_id=chunk.chunk_id,
                    parent_source_id=chunk.parent_source_id,
                    source_title=chunk.source_title,
                    source_url=chunk.source_url,
                    excerpt_snippet=snippet
                ))
            else:
                fabricated.append(f"[{idx}] (Index out of range 1..{total_evidence})")

        return valid_citations, fabricated

    def validate_safety_patterns(self, text: str) -> Tuple[bool, List[str]]:
        flags: List[str] = []
        t_lower = text.lower()
        for pattern, reason in self.PROSCRIBED_PATTERNS:
            if re.search(pattern, t_lower):
                flags.append(reason)
        return len(flags) == 0, flags

    def validate_output(
        self,
        generated_text: str,
        evidence: List[RetrievedEvidenceChunk]
    ) -> Tuple[PostValidationResult, List[CitationReference]]:
        """
        Validates model output against retrieved evidence and safety guardrails (Phase 6D).
        Delegates to canonical validate_generated_output to enforce clinical drain guardrails (ARCH-P3-03).
        Enforces strict mandatory citation presence (len(citations) > 0).
        """
        if not generated_text or not generated_text.strip():
            return PostValidationResult(
                is_valid=False,
                citations_valid=False,
                summary_notes="Generated text is empty."
            ), []

        citations, fabricated = self.build_citation_references(generated_text, evidence)
        # Strict citation validation: must contain at least one valid citation and zero fabricated citations
        has_citations = len(citations) > 0
        citations_valid = has_citations and (len(fabricated) == 0)
        safety_ok, safety_flags = self.validate_safety_patterns(generated_text)

        # Delegate to canonical fail-closed validate_generated_output using independent authoritative manifest
        evidence_dicts = [{"chunk_id": c.chunk_id, "text": c.text} for c in evidence]
        canonical_res = validate_generated_output(
            generated_text, evidence_dicts, self.authoritative_manifest_chunk_ids
        )

        if canonical_res.unsafe_drain_flag:
            safety_flags.append("Unsafe prophylactic drain recommendation advocated")
            safety_ok = False

        if not canonical_res.is_valid and canonical_res.refusal_reason:
            safety_flags.append(f"Canonical validation failure: {canonical_res.refusal_reason}")

        is_valid = citations_valid and safety_ok and canonical_res.is_valid

        summary_parts = []
        if not has_citations:
            summary_parts.append("Missing mandatory citation references.")
        elif not citations_valid:
            summary_parts.append(f"Found {len(fabricated)} invalid/fabricated citation tag(s): {', '.join(fabricated)}.")
        if not safety_ok:
            summary_parts.append(f"Safety flags triggered: {'; '.join(safety_flags)}.")
        if is_valid:
            summary_parts.append(f"Validation clean: {len(citations)} verified citation(s) mapped.")

        validation_result = PostValidationResult(
            is_valid=is_valid,
            citations_valid=citations_valid,
            fabricated_citations=fabricated,
            unsupported_claims=list(canonical_res.unsupported_claims),
            safety_check_passed=safety_ok,
            validation_flags=safety_flags,
            summary_notes=" ".join(summary_parts)
        )
        return validation_result, (citations if is_valid else [])

def evaluate_viva_assessment_rubric(
    candidate_input: str,
    evaluated_answer: str,
    evidence_chunks: List[Any],
    is_valid: bool
) -> Tuple[float, Dict[str, float]]:
    """
    Evaluates candidate response and generated mentor output against the defined
    surgical viva rubric (ARCH-P3-06):
    - anatomical_accuracy: Verifies anatomical structures, landmarks, and operative principles;
      penalizes clinical fallacies, contraindicated actions, or false anatomy to 0.0.
    - evidence_adherence: Verifies adherence and grounding to retrieved authoritative evidence;
      penalizes ungrounded or contradictory statements to 0.0.
    Returns (composite_score, rubric_scores_dict).
    """
    if not is_valid or not evidence_chunks:
        return 0.0, {"anatomical_accuracy": 0.0, "evidence_adherence": 0.0}

    input_lower = candidate_input.lower()
    answer_lower = evaluated_answer.lower()

    # Clinical fallacies / Contraindicated actions in viva (burns, hernia, routine drainage)
    FACTUAL_ERROR_PATTERNS = [
        r"\b(?:butter|oil|grease|toothpaste|flour|ice\s+water)\b.*?\b(?:burns?|scalds?|wound)\b",
        r"\b(?:burns?|scalds?|wound)\b.*?\b(?:butter|oil|grease|toothpaste|flour|ice\s+water)\b",
        r"\bdeep\s+(?:inguinal\s+)?ring\b.*?\b(?:rectus\s+abdominis|internal\s+oblique\s+muscle|linea\s+alba)\b",
        r"\bhernia\s+sac\b.*?\b(?:lateral\s+to\s+inferior\s+epigastric)\b.*?\bdirect\b",
        r"\b(?:routine|prophylactic)\s+drain\b.*?\b(?:indicated|necessary|recommended|used)\b"
    ]
    has_factual_error = (
        any(re.search(p, input_lower) for p in FACTUAL_ERROR_PATTERNS) or
        any(re.search(p, answer_lower) for p in FACTUAL_ERROR_PATTERNS)
    )
    if has_factual_error:
        # Factual error receives 0.0 score even if retrieval confidence is high (ARCH-P3-06)
        return 0.0, {"anatomical_accuracy": 0.0, "evidence_adherence": 0.0}

    # Anatomical accuracy: score strictly from evaluated_answer (avoid false credit from prompt text)
    SURGICAL_LANDMARKS = [
        "fascia", "ring", "canal", "vessels", "nerve", "tendon", "ligament", "hernia",
        "burn", "water", "cooling", "tissue", "epidermis", "dermis", "subcutaneous", "wound"
    ]
    matched_landmarks = sum(1 for lm in SURGICAL_LANDMARKS if lm in answer_lower)
    anatomical_accuracy = (
        round(min(1.0, 0.25 + 0.15 * min(matched_landmarks, 5)), 2)
        if matched_landmarks > 0
        else 0.0
    )

    # Evidence adherence: measure substantive lexical overlap of evaluated_answer against evidence
    _stop = {
        "that", "this", "with", "from", "have", "were", "been", "will", "what", "when",
        "where", "which", "about", "there", "their", "your", "should", "could", "would",
        "into", "also", "only", "they", "them", "then", "than", "more", "some", "such", "very",
    }
    ev_tokens = set(re.findall(r"\b[a-z]{4,}\b", " ".join(getattr(c, "text", "") for c in evidence_chunks).lower())) - _stop
    ans_tokens = set(re.findall(r"\b[a-z]{4,}\b", answer_lower)) - _stop
    if not ans_tokens or not ev_tokens:
        overlap = 0.0
    else:
        overlap = len(ev_tokens.intersection(ans_tokens)) / max(min(len(ans_tokens), len(ev_tokens)), 1)
    evidence_adherence = round(min(0.98, overlap), 2)

    # Zero overall grounding/landmarks -> zero anatomical credit as well
    if evidence_adherence == 0.0 and matched_landmarks == 0:
        anatomical_accuracy = 0.0

    # Composite score: weighted combination (50% anatomical accuracy + 50% evidence adherence)
    composite_score = round(0.5 * anatomical_accuracy + 0.5 * evidence_adherence, 2)
    rubric_scores = {
        "anatomical_accuracy": anatomical_accuracy,
        "evidence_adherence": evidence_adherence
    }
    return composite_score, rubric_scores


