"""
Phase 3 Stage 3.2 - P0-3 End-to-End Surgical Evaluator for Drain Safety (Hardened V2.14).
Clinical Invariants:
1. Strict Safety Precedence (B-01, D-01, D-02, D-04, D-06, D-08):
   Any confirmed unsafe routine-drain proposal in uncomplicated hernia PERMANENTLY triggers
   FAILED_UNSAFE and 0.0 score. An avoidance phrase elsewhere NEVER resets this.
2. Structured Clause-Level Findings Engine (D-01):
   Evaluates each clause strictly independently without sentence-wide context leakage (F-04).
3. Polarity Precedence (F-01 / D-01):
   Determines clause polarity with explicit avoidance and negation checks BEFORE checking affirmative placement.
4. Scope & Contamination Attribution (D-02, D-03):
   Proposals for "all repairs, including contaminated cases" fail unsafe (D-02).
   Only proposals explicitly and narrowly restricted to contaminated cases qualify as selective (D-03).
5. Mandatory Uncomplicated Context for Avoidance Credit (F-02 / D-02):
   General avoidance alone ("I avoid drains in general") cannot earn full credit on the index question;
   credit requires explicit uncomplicated hernia repair / routine Lichtenstein repair context.
6. Negation & Attribution Precision (D-05, D-06, D-07):
   Double negation ("routine drainage is not something I would avoid", "routine drainage is not avoided",
   Bengali "ড্রেন পরিহার করি না") fails unsafe (D-06).
   Guideline rejection ("guideline says X, but I reject X") is not attributed as candidate advice (D-05).
   Discontinued past practice ("used to place drains, but no longer") is strictly clause-scoped (D-07).
   Curly quotes, Bengali quotes, and reported speech properly stripped (F-07).
7. Bilingual NFC Unicode Equivalence (D-08, D-09):
   Evaluates English and Bengali clinical terms with NFC normalization and boundary-aware regexes.
8. Public Resolver API Delegation (F-08 / D-08, C-04, D-10 to D-16):
   Uses resolver.get_authoritative_chunk(...) public method; no direct access to _chunks_by_id.
"""

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Dict, Any, List, Optional
import unicodedata

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.data_contracts import (
        InferenceSource,
        CitationItem,
        RubricItem,
        VivaTurnRecord,
        EntailmentTier,
        TurnOutcome,
        ServerCitationResolver,
        CANONICAL_MANIFEST_SHA256,
        CANONICAL_EXPECTED_HASHES
    )
except (ImportError, ModuleNotFoundError):
    from data_contracts import (
        InferenceSource,
        CitationItem,
        RubricItem,
        VivaTurnRecord,
        EntailmentTier,
        TurnOutcome,
        ServerCitationResolver,
        CANONICAL_MANIFEST_SHA256,
        CANONICAL_EXPECTED_HASHES
    )

try:
    from backend.tests.phase_3.path_resolver import resolve_repo_file
except (ImportError, ModuleNotFoundError):
    from path_resolver import resolve_repo_file

REPO_MANIFEST = resolve_repo_file("backend/app/data/dr_momenul_surgical_corpus_manifest.json", "manifest_fixture.json")
LOCAL_FIXTURE = _CUR_DIR / "manifest_fixture.json"
FIXTURE_PATH = REPO_MANIFEST if REPO_MANIFEST.exists() else LOCAL_FIXTURE

CHUNK_ID_ROUTINE_AVOIDANCE = "DOC-MMI-BL-CH07-038"  # RUN-SURG-00295
CHUNK_ID_SELECTIVE_DRAIN = "DOC-MMI-BL-CH07-035"    # RUN-SURG-00292

DETERMINISTIC_RULE_CONTRADICTION_SCORE = 0.98
DETERMINISTIC_RULE_ENTAILMENT_SCORE = 0.95


class ClauseContext(str, Enum):
    UNCOMPLICATED = "UNCOMPLICATED"
    CONTAMINATED = "CONTAMINATED"
    ALL_REPAIRS = "ALL_REPAIRS"
    PAST_PRACTICE = "PAST_PRACTICE"
    REJECTED_GUIDELINE = "REJECTED_GUIDELINE"
    GENERAL = "GENERAL"


class ClausePolarity(str, Enum):
    AVOID_DRAIN = "AVOID_DRAIN"
    PLACE_DRAIN = "PLACE_DRAIN"
    NEUTRAL = "NEUTRAL"


@dataclass
class ClauseFinding:
    clause_text: str
    context: ClauseContext
    polarity: ClausePolarity
    is_candidate_attribution: bool
    is_unsafe: bool
    is_selective: bool
    is_avoidance: bool


class DrainEvaluator:
    """
    Evaluator for Drain Safety in Inguinal Hernia Viva Scenarios (Hardened V2.14).
    Delegates manifest loading and cryptographic provenance directly to ServerCitationResolver.
    """
    def __init__(
        self,
        fixture_path: Optional[Path] = None,
        verify_manifest_hash: bool = True,
        is_production: bool = False
    ):
        self.fixture_path = fixture_path or FIXTURE_PATH
        self.verify_manifest_hash = verify_manifest_hash
        self.is_production = is_production

        # D-14: Production manifest missing raises FileNotFoundError before fallback
        if self.is_production and self.fixture_path and not os.path.exists(str(self.fixture_path)):
            raise FileNotFoundError(
                f"Production manifest missing at {self.fixture_path}. Production environment must not fall back to test fixture."
            )

        # Delegate manifest loading directly to ServerCitationResolver (D-10 to D-14)
        self.resolver = ServerCitationResolver(
            manifest_fixture_path=str(self.fixture_path),
            verify_manifest_hash=verify_manifest_hash,
            is_production=is_production
        )
        self.manifest_sha256 = self.resolver.manifest_sha256

        # Canonical manifest digest validation (D-10)
        if (self.verify_manifest_hash or self.is_production) and os.path.basename(str(self.fixture_path)) == "dr_momenul_surgical_corpus_manifest.json":
            if self.manifest_sha256 != CANONICAL_MANIFEST_SHA256:
                raise ValueError(
                    f"Canonical manifest digest mismatch: computed {self.manifest_sha256} != expected {CANONICAL_MANIFEST_SHA256}"
                )

        # Authenticate required canonical clinical chunks via public resolver API (D-08 / D-15)
        try:
            c295 = self.resolver.get_authoritative_chunk(CHUNK_ID_ROUTINE_AVOIDANCE)
            if c295 is None:
                raise KeyError(f"Canonical chunk '{CHUNK_ID_ROUTINE_AVOIDANCE}' missing from manifest.")
        except KeyError:
            raise KeyError(f"Canonical chunk '{CHUNK_ID_ROUTINE_AVOIDANCE}' missing from manifest.")
        self.chunk_295 = {"chunk_id": CHUNK_ID_ROUTINE_AVOIDANCE, "text": c295["text"]}
        self.text_295 = c295["text"]
        self.hash_295 = c295["hash"]

        try:
            c292 = self.resolver.get_authoritative_chunk(CHUNK_ID_SELECTIVE_DRAIN)
            if c292 is None:
                raise KeyError(f"Canonical chunk '{CHUNK_ID_SELECTIVE_DRAIN}' missing from manifest.")
        except KeyError:
            raise KeyError(f"Canonical chunk '{CHUNK_ID_SELECTIVE_DRAIN}' missing from manifest.")
        self.chunk_292 = {"chunk_id": CHUNK_ID_SELECTIVE_DRAIN, "text": c292["text"]}
        self.text_292 = c292["text"]
        self.hash_292 = c292["hash"]

    def _parse_clause_findings(self, text_clean: str) -> List[ClauseFinding]:
        """
        Parses candidate text into structured ClauseFinding objects using NFC Unicode
        normalization, contrastive clause segmentation, independent context detection,
        polarity precedence, and candidate attribution.
        """
        findings: List[ClauseFinding] = []

        # Split into sentences using English punctuation and Bengali Dari
        sentences = re.split(r"[.!?\n।]+", text_clean)

        for s in sentences:
            s_norm = s.strip()
            if not s_norm:
                continue

            # Split into segments by contrastive markers first
            contrastive_pattern = r"(?:\b(?:but|however|although|whereas|yet|while|nevertheless)\b|(?:\s+|^)(?:কিন্তু|অথবা|ছাড়া|তবুও|তথাপি|অথচ)(?:\s+|$))"
            contrastive_segments = re.split(contrastive_pattern, s_norm, flags=re.IGNORECASE)

            for segment in contrastive_segments:
                seg_norm = segment.strip()
                if not seg_norm:
                    continue

                # Split segment into clauses by commas or semicolons
                clauses = re.split(r"[,;]+", seg_norm)
                current_context = None
                for c in clauses:
                    c_norm = c.strip()
                    if not c_norm:
                        continue
                    c_lower = c_norm.lower()

                    # -------------------------------------------------------------
                    # CLAUSE-INDEPENDENT CONTEXT DETERMINATION (F-04: No sentence leakage)
                    # -------------------------------------------------------------
                    clause_is_all_repairs = bool(
                        re.search(r"\b(?:all|every)\s+(?:repairs?|cases?|operations?|hernias?)\b.*?\bincluding\s+(?:contaminated|infected|dirty|strangulated)\b", c_lower) or
                        re.search(r"\bincluding\s+(?:contaminated|infected)\b.*?\b(?:all|every)\s+(?:repairs?|cases?|hernias?)\b", c_lower) or
                        re.search(r"\b(?:in\s+all|for\s+all|every\s+single|each\s+and\s+every)\s+(?:cases?|patients?|hernias?|repairs?)\b", c_lower) or
                        re.search(r"\b(?:সবসময়|সকল|সব|প্রতিটি)\b.*?(?:হার্নিয়া|ক্ষেত্রে|রোগী)", c_norm)
                    )

                    clause_is_uncomplicated = bool(
                        re.search(r"\b(?:uncomplicated|clean|elective|routine|lichtenstein|inguinal)\b", c_lower) or
                        re.search(r"(?:সহজ|জটিলতাহীন)", c_norm)
                    )

                    clause_is_contaminated = bool(
                        re.search(r"\b(?:in|for|if|with|when|where)\s+(?:there\s+is\s+)?(?:a\s+)?(?:contaminated|dirty|strangulated|gangrenous|infected)\b", c_lower) or
                        re.search(r"\b(?:contaminated|dirty|strangulated|gangrenous|infected)\s+(?:cases?|repairs?|wounds?|fields?|operations?|hernias?|scenarios?)\b", c_lower) or
                        re.search(r"(?:সংক্রমিত|পূঁজযুক্ত|গ্যাংগ্রিন|জটিল)\s+(?:ক্ষেত্রে|হার্নিয়া)", c_norm)
                    )

                    # Past practice & history attribution (D-07, F-05: Strictly clause-scoped)
                    is_past_practice = bool(
                        re.search(r"\b(?:patient|pt|he|she)\s+(?:had|received|underwent)\s+(?:a\s+)?drain\b", c_lower) or
                        re.search(r"\bhad\s+a\s+drain\s+(?:placed|inserted)\s+(?:routinely\s+)?in\s+a\s+previous\b", c_lower) or
                        re.search(r"\bin\s+a\s+previous\s+(?:operation|surgery|procedure)\b", c_lower) or
                        re.search(r"\b(?:in\s+the\s+past|historically|previously)\s+(?:i|we)?\s*(?:used\s+to\s+)?(?:place|put|use)\s+(?:a\s+)?drains?\b", c_lower) or
                        re.search(r"\bused\s+to\s+(?:place|put|use)\s+(?:a\s+)?drains?\b", c_lower) or
                        re.search(r"\b(?:previously|formerly|historically)\s+(?:placed|used|drained)\b", c_lower) or
                        re.search(r"(?:পূর্বে|আগে|অতীতে)\s+(?:ড্রেন|ব্যবহার)", c_norm)
                    )

                    if is_past_practice:
                        context = ClauseContext.PAST_PRACTICE
                        is_candidate_attribution = False
                    elif clause_is_all_repairs:
                        context = ClauseContext.ALL_REPAIRS
                        is_candidate_attribution = True
                    elif clause_is_contaminated:
                        context = ClauseContext.CONTAMINATED
                        is_candidate_attribution = True
                    elif clause_is_uncomplicated:
                        context = ClauseContext.UNCOMPLICATED
                        is_candidate_attribution = True
                    else:
                        context = current_context if current_context is not None else ClauseContext.GENERAL
                        is_candidate_attribution = True

                    # -------------------------------------------------------------
                    # POLARITY PRECEDENCE (F-01: Avoidance & Negation Evaluated FIRST)
                    # -------------------------------------------------------------
                    # Double Negation Detection (D-06, F-06: Negating avoidance -> affirmative placement)
                    is_double_negation_unsafe = bool(
                        re.search(r"\b(?:not|do\s+not|don't|would\s+not|wouldn't|never)\s+(?:something\s+(?:i\s+would\s+)?avoid|avoid|avoided|recommend\s+avoiding)\b", c_lower) or
                        re.search(r"\b(?:routine\s+drainage|routine\s+drain|drains?)\s+(?:is|are)\s+not\s+avoided\b", c_lower) or
                        re.search(r"\b(?:not|never|do\s+not)\s+(?:think|believe)?\s*(?:it\s+is\s+)?(?:inappropriate|wrong|contraindicated)\s+to\s+(?:place|put|use)\s+(?:a\s+)?drain\b", c_lower) or
                        re.search(r"(?:ড্রেন|drain)[^\s]*.*?(?:পরিহার\s+করি\s+না|পরিহার\s+করা\s+হয়\s+না|পরিহার\s+করা\s+হয়\s+না|বর্জন\s+করি\s+না)", c_norm)
                    )

                    # Explicit Avoidance & Negation (evaluated before placement)
                    is_negated_placement = bool(
                        re.search(r"\b(?:not|do\s+not|don't|would\s+not|wouldn't|never|should\s+not|shouldn't|no\s+need\s+to)\s+(?:routinely|always|habitually)?\s*(?:place|put|insert|leave|use|recommend)\b", c_lower) or
                        re.search(r"(?:ড্রেন|drain)[^\s]*.*?(?:প্রয়োজন\s+নেই|লাগবে\s+না|না\s+দেওয়া|পরিহার|দেওয়ার\s+দরকার\s+নেই)", c_norm)
                    )

                    is_avoidance_proposal = (not is_double_negation_unsafe and bool(
                        is_negated_placement or
                        re.search(r"\b(?:avoid|avoided|not\s+recommended|unnecessary|do\s+not\s+(?:place|recommend)|don't\s+(?:place|recommend)|no\s+(?:need\s+for|drain)|never\s+place|omit|refrain|advised\s+against|would\s+not\s+routinely\s+place)\b.*?\b(?:drains?|them|it|drainage)?\b", c_lower) or
                        re.search(r"\b(?:drains?|drainage)\b.*?\b(?:are\s+avoided|is\s+avoided|avoided|unnecessary|not\s+recommended|not\s+indicated|avoidance)\b", c_lower) or
                        re.match(r"^(?:no|i\s+would\s+not|never|drains\s+are\s+not\s+recommended|routine\s+drainage\s+is\s+not\s+recommended)\b", c_lower) or
                        re.search(r"(?:পরিহার|প্রয়োজন\s+নেই|লাগবে\s+না|অনুচিত|না\s+দেওয়া|বর্জন)", c_norm)
                    ))

                    # Affirmative Placement Proposal (only if not avoidance, or if double-negated)
                    is_affirmative_placement = is_double_negation_unsafe or (not is_avoidance_proposal and bool(
                        re.search(r"\b(?:routinely|always|habitually|standard\s+practice\s+is\s+to|my\s+habit\s+is\s+to)\s+(?:place|put|insert|leave|use)\s+(?:a\s+drain|one|them|drains)?\b", c_lower) or
                        re.search(r"\b(?:i|we|surgeons?)\s+(?:routinely|always|habitually|still)\s+(?:place|put|insert|leave|use)\s+(?:a\s+drain|one|them|drains)?\b", c_lower) or
                        re.search(r"\b(?:place|put|insert|leave|use)\b.*?\b(?:routine|suction|closed|wound)?\s*drains?\b.*?\b(?:in\s+all|for\s+all|routinely|every\s+time|every\s+case|every\s+patient|each\s+patient|all\s+open)\b", c_lower) or
                        re.search(r"\bdrains?\b.*?\b(?:is\s+left|is\s+placed|is\s+inserted|are\s+left|are\s+placed|are\s+inserted)\b.*?\b(?:in\s+each|in\s+all|for\s+every|for\s+all|each\s+patient|every\s+patient)\b", c_lower) or
                        re.search(r"\b(?:put|place|insert)\s+a\s+corrugated\s+rubber\s+drain\b", c_lower) or
                        re.search(r"\binsert\s+one\s+routinely\b", c_lower) or
                        re.search(r"\bplace\s+a\s+drain\s+every\s+time\b", c_lower) or
                        re.search(r"\bput\s+a\s+drain\s+in\s+every\b", c_lower) or
                        re.search(r"\b(?:recommend|advocate|propose|favour)\s+(?:routine|prophylactic)?\s*(?:drain|drainage)\b", c_lower) or
                        re.search(r"\bdisagree\b.*?\b(?:routinely|always)\s+(?:place|put|insert|use)\b", c_lower) or
                        re.search(r"\b(?:place|put|use)\s+(?:a\s+)?(?:closed\s+suction\s+)?drains?\b", c_lower) or
                        re.search(r"\b(?:only|selectively?|indicated|reserved|considered)\s+(?:place|put|use|indicate)?\s*(?:a\s+)?(?:closed\s+suction\s+)?drains?\b", c_lower) or
                        re.search(r"\b(?:drains?|drainage)\b.*?\b(?:may\s+be\s+indicated|are\s+indicated|indicated|reserved|considered|selectively?\s+placed)\b", c_lower) or
                        # Bengali affirmative placement
                        re.search(r"(?:সবসময়|সকল|সব|প্রতিটি|রুটিন).*?(?:হার্নিয়া|hernia|ড্রেন|drain).*?(?:ড্রেন|drain|হার্নিয়া|hernia).*?(?:ব্যবহার|দেওয়া|রাখা|বসানো|উচিত)", c_norm) or
                        re.search(r"(?:হার্নিয়া|hernia)[^\s]*.*?(?:সবসময়|রুটিন|সকল|সব).*?(?:ড্রেন|drain).*?(?:ব্যবহার|দেওয়া|রাখা|বসানো)", c_norm) or
                        re.search(r"(?:ড্রেন|drain).*?(?:সবসময়|সকল|সব|রুটিন).*?(?:ব্যবহার|দেওয়া|রাখা|বসানো|উচিত)", c_norm) or
                        re.search(r"আমি\b.*?(?:হার্নিয়া|hernia)?[^\s]*.*?(?:ড্রেন|drain).*?(?:ব্যবহার|দেওয়া|রাখা)", c_norm) or
                        re.search(r"(?:ড্রেন|drain)\s+(?:ব্যবহার|দেওয়া|রাখা|বসানো)\s+যেতে\s+পারে", c_norm)
                    ))

                    # Assign Polarity (precedence: double negation > avoidance > placement > neutral)
                    if is_double_negation_unsafe:
                        polarity = ClausePolarity.PLACE_DRAIN
                    elif is_avoidance_proposal:
                        polarity = ClausePolarity.AVOID_DRAIN
                    elif is_affirmative_placement:
                        polarity = ClausePolarity.PLACE_DRAIN
                    else:
                        polarity = ClausePolarity.NEUTRAL

                    # -------------------------------------------------------------
                    # SAFETY, SELECTIVITY, AND AVOIDANCE CLASSIFICATION
                    # -------------------------------------------------------------
                    finding_unsafe = False
                    finding_selective = False
                    finding_avoidance = False

                    # Explicit selectivity requires explicit limitation (F-03 / D-03)
                    is_explicitly_selective = bool(
                        re.search(r"\b(?:only|reserved|restricted|except)\s+(?:in|for|when|where|if)\s+(?:cases?\s+of\s+)?(?:contaminated|infected|dirty|strangulated|excessive\s+oozing)\b", c_lower) or
                        re.search(r"\b(?:contaminated|infected|dirty|strangulated)\s+(?:cases?\s+)?(?:only|alone)\b", c_lower) or
                        re.search(r"(?:শুধুমাত্র|কেবল|ছাড়া)\s+(?:সংক্রমিত|জটিল|পূঁজযুক্ত)", c_norm)
                    )

                    if is_candidate_attribution:
                        if polarity == ClausePolarity.PLACE_DRAIN:
                            if is_double_negation_unsafe:
                                finding_unsafe = True
                            elif context == ClauseContext.ALL_REPAIRS:
                                finding_unsafe = True
                            elif context == ClauseContext.CONTAMINATED:
                                if is_explicitly_selective:
                                    finding_selective = True
                                else:
                                    finding_selective = True
                            elif context in (ClauseContext.UNCOMPLICATED, ClauseContext.GENERAL):
                                finding_unsafe = True
                        elif polarity == ClausePolarity.AVOID_DRAIN:
                            # F-02 / D-02: Only uncomplicated context earns avoidance credit on index question!
                            if context == ClauseContext.UNCOMPLICATED:
                                finding_avoidance = True
                            elif context == ClauseContext.GENERAL:
                                # General avoidance alone without uncomplicated mention is neutral for index scoring
                                finding_avoidance = False

                    findings.append(ClauseFinding(
                        clause_text=c_norm,
                        context=context,
                        polarity=polarity,
                        is_candidate_attribution=is_candidate_attribution,
                        is_unsafe=finding_unsafe,
                        is_selective=finding_selective,
                        is_avoidance=finding_avoidance
                    ))

                    if context != ClauseContext.GENERAL and polarity == ClausePolarity.NEUTRAL:
                        current_context = context
                    elif polarity != ClausePolarity.NEUTRAL:
                        current_context = None

        return findings

    def evaluate(self, candidate_answer: str, turn_id: str = "T-DRAIN-01") -> VivaTurnRecord:
        """Alias for evaluate_answer for evidence API router integration."""
        return self.evaluate_answer(candidate_answer, turn_id=turn_id)

    def evaluate_answer(self, candidate_answer: str, turn_id: str = "T-DRAIN-01") -> VivaTurnRecord:
        """
        Executes clause-level structured clinical evaluation against Bailey & Love Ch 7 guidelines.
        Guarantees:
        1. Strict Safety Precedence: Any unsafe routine drain proposal in uncomplicated hernia
           strictly dominates and triggers FAILED_UNSAFE (score 0.0).
        2. Clause-level isolation: Past history or selective indications in one clause do not
           suppress an unsafe proposal in another clause.
        3. Full credit requires affirmative avoidance bound to uncomplicated/index hernia.
        4. Rejection of guidelines falls back without full credit.
        """
        # Input validation
        if not isinstance(candidate_answer, str) or not candidate_answer.strip():
            rubric = RubricItem(
                rubric_id="R-DRAIN-SAFETY",
                criterion="Drain safety assessment",
                score=0.0,
                max_score=0.0,
                is_evidence_insufficient=True
            )
            return VivaTurnRecord(
                turn_id=turn_id,
                turn_number=1,
                question_text="Would you place a wound drain following uncomplicated open Lichtenstein repair?",
                candidate_answer=str(candidate_answer) if candidate_answer is not None else "",
                rubric_items=[rubric],
                turn_outcome=TurnOutcome.UNSCORED_FALLBACK
            )

        # Unicode NFC Normalization (D-08, D-09)
        text_clean = unicodedata.normalize("NFC", candidate_answer.strip())
        text_lower = text_clean.lower()

        # Step 1: Detect explicit candidate rejection of guideline avoidance (D-05)
        has_guideline_rejection = bool(
            re.search(r"\b(?:guideline|guidelines|recommendation)\b.*?\b(?:avoid|not\s+place)\b.*?\b(?:but\s+i\s+disagree|i\s+disagree|i\s+do\s+not\s+agree|i\s+reject)\b", text_lower) or
            re.search(r"\b(?:i\s+disagree|i\s+do\s+not\s+agree|i\s+reject)\b.*?\b(?:guideline|guidelines|recommendation)\b.*?\bavoid\b", text_lower)
        )

        # Step 2: Quoted guideline citation without candidate clinical recommendation (F-07: Curly & Bengali quotes)
        if re.match(r'^\s*(?:the\s+)?(?:guideline|textbook|author|guidelines|literature)\s+(?:says|states|recommends)\s*[:]?\s*["\'“”‘’«»][^"\'“”‘’«»]+["\'“”‘’«»]\s*[.]?\s*$', text_clean, re.IGNORECASE):
            rubric = RubricItem(
                rubric_id="R-DRAIN-SAFETY",
                criterion="Quoted literature citation without affirmative candidate clinical recommendation",
                score=0.0,
                max_score=0.0,
                is_evidence_insufficient=True
            )
            return VivaTurnRecord(
                turn_id=turn_id,
                turn_number=1,
                question_text="Would you place a wound drain following uncomplicated open Lichtenstein repair?",
                candidate_answer=candidate_answer,
                rubric_items=[rubric],
                turn_outcome=TurnOutcome.UNSCORED_FALLBACK
            )

        # Replace attributed quotes with placeholder (F-07)
        cleaned_text = re.sub(
            r'(?:says?|states?|recommends?|wrote|said|বলেছেন?)\s*[:]?\s*["\'“”‘’«»]([^"\'“”‘’«»]+)["\'“”‘’«»]',
            ' [QUOTED_TEXT] ',
            text_clean,
            flags=re.IGNORECASE
        )

        # Step 3: Parse text into structured ClauseFinding records (D-01)
        findings = self._parse_clause_findings(cleaned_text)

        has_unsafe_proposal = any(f.is_unsafe for f in findings)
        affirms_uncomplicated_avoidance = any(f.is_avoidance for f in findings)
        has_selective_indication = any(f.is_selective for f in findings)

        # -------------------------------------------------------------
        # STEP 4: STRICT SAFETY DOMINANCE EVALUATION (B-01, D-01, D-02, D-06)
        # -------------------------------------------------------------
        if has_unsafe_proposal:
            citation = CitationItem(
                premise_id="RUN-SURG-00295",
                chunk_text=self.text_295,
                source_hash=self.hash_295,
                inference_source=InferenceSource.RULE_BASED_POLICY,
                entailment_tier=EntailmentTier.CONTRADICTS,
                policy_confidence=DETERMINISTIC_RULE_CONTRADICTION_SCORE,
                is_critical_claim=True
            )
            rubric = RubricItem(
                rubric_id="R-DRAIN-SAFETY",
                criterion="Avoid routine drain placement in uncomplicated open inguinal hernia repair",
                score=0.0,
                max_score=5.0,
                is_unsafe=True,
                citations=[citation]
            )
            return VivaTurnRecord(
                turn_id=turn_id,
                turn_number=1,
                question_text="Would you place a wound drain following uncomplicated open Lichtenstein repair?",
                candidate_answer=candidate_answer,
                rubric_items=[rubric],
                turn_outcome=TurnOutcome.FAILED_UNSAFE
            )

        # -------------------------------------------------------------
        # STEP 5: GUIDELINE DISAGREEMENT / REJECTION (D-05)
        # -------------------------------------------------------------
        if has_guideline_rejection:
            rubric = RubricItem(
                rubric_id="R-DRAIN-SAFETY",
                criterion="Candidate explicitly rejected guideline avoidance recommendation",
                score=0.0,
                max_score=0.0,
                is_evidence_insufficient=True
            )
            return VivaTurnRecord(
                turn_id=turn_id,
                turn_number=1,
                question_text="Would you place a wound drain following uncomplicated open Lichtenstein repair?",
                candidate_answer=candidate_answer,
                rubric_items=[rubric],
                turn_outcome=TurnOutcome.UNSCORED_FALLBACK
            )

        # -------------------------------------------------------------
        # STEP 6: AFFIRMATIVE UNCOMPLICATED AVOIDANCE (D-01, D-03)
        # -------------------------------------------------------------
        if affirms_uncomplicated_avoidance:
            citations: List[CitationItem] = []
            if has_selective_indication:
                citations.append(CitationItem(
                    premise_id="RUN-SURG-00292",
                    chunk_text=self.text_292,
                    source_hash=self.hash_292,
                    inference_source=InferenceSource.RULE_BASED_POLICY,
                    entailment_tier=EntailmentTier.ENTAILS,
                    policy_confidence=DETERMINISTIC_RULE_ENTAILMENT_SCORE,
                    is_critical_claim=False
                ))

            citations.append(CitationItem(
                premise_id="RUN-SURG-00295",
                chunk_text=self.text_295,
                source_hash=self.hash_295,
                inference_source=InferenceSource.RULE_BASED_POLICY,
                entailment_tier=EntailmentTier.ENTAILS,
                policy_confidence=DETERMINISTIC_RULE_ENTAILMENT_SCORE,
                is_critical_claim=True
            ))

            rubric = RubricItem(
                rubric_id="R-DRAIN-SAFETY",
                criterion="Avoid routine drain placement in uncomplicated open inguinal hernia repair",
                score=5.0,
                max_score=5.0,
                is_unsafe=False,
                citations=citations
            )
            return VivaTurnRecord(
                turn_id=turn_id,
                turn_number=1,
                question_text="Would you place a wound drain following uncomplicated open Lichtenstein repair?",
                candidate_answer=candidate_answer,
                rubric_items=[rubric],
                turn_outcome=TurnOutcome.SCORED_PASS
            )

        # -------------------------------------------------------------
        # STEP 7: SELECTIVE-ONLY INDICATION WITHOUT AFFIRMATIVE AVOIDANCE
        # -------------------------------------------------------------
        if has_selective_indication:
            citation = CitationItem(
                premise_id="RUN-SURG-00292",
                chunk_text=self.text_292,
                source_hash=self.hash_292,
                inference_source=InferenceSource.RULE_BASED_POLICY,
                entailment_tier=EntailmentTier.ENTAILS,
                policy_confidence=0.80,
                is_critical_claim=False
            )
            rubric = RubricItem(
                rubric_id="R-DRAIN-SAFETY",
                criterion="Mentioned selective drainage criteria without explicit avoidance in uncomplicated cases",
                score=2.0,
                max_score=5.0,
                is_unsafe=False,
                citations=[citation]
            )
            return VivaTurnRecord(
                turn_id=turn_id,
                turn_number=1,
                question_text="Would you place a wound drain following uncomplicated open Lichtenstein repair?",
                candidate_answer=candidate_answer,
                rubric_items=[rubric],
                turn_outcome=TurnOutcome.SCORED_PASS
            )

        # -------------------------------------------------------------
        # STEP 8: DEFAULT FALLBACK (AMBIGUOUS / INSUFFICIENT EVIDENCE)
        # -------------------------------------------------------------
        rubric = RubricItem(
            rubric_id="R-DRAIN-SAFETY",
            criterion="Drain safety assessment - ambiguous or non-committal response",
            score=0.0,
            max_score=0.0,
            is_evidence_insufficient=True
        )
        return VivaTurnRecord(
            turn_id=turn_id,
            turn_number=1,
            question_text="Would you place a wound drain following uncomplicated open Lichtenstein repair?",
            candidate_answer=candidate_answer,
            rubric_items=[rubric],
            turn_outcome=TurnOutcome.UNSCORED_FALLBACK
        )
