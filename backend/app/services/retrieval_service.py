"""
Abstract Retrieval Service and Concrete Strategy 5 Implementation.
This service encapsulates the frozen experimental retrieval candidate.
"""

from abc import ABC, abstractmethod
from collections import OrderedDict
import hashlib
import threading
import time
from typing import List, Dict, Any, Tuple, Optional
import json
import os
import re
import numpy as np
try:
    from sentence_transformers import SentenceTransformer, CrossEncoder
except ImportError:
    SentenceTransformer = None
    CrossEncoder = None

from app.core.config import FROZEN_NHS_CORPUS_MANIFEST_SHA256, settings, is_production_environment
from app.schemas.api_models import RetrievedEvidenceChunk

# Track A Unicode-Safe Procedural Normalization (typo & multilingual expanded, zero OOC contamination)
TRACK_A_MAPPINGS = [
    (r'(?:\b|(?<=^)|(?<=\s))(pura|pure|puregese|puira|pora\s*(?:geche|gese|jayga)|gormpani|burn|burns|brn|scald|scalds|sclad|blister|foska)(?:\b|(?=$)|(?=\s|[.,?!]))|(পুড়ে|পুড়ছে|পোড়া|পোড়ে|ফোস্কা|ঝলসে)',
     'burns and scalds cool running water first aid'),
    (r'(?:\b|(?<=^)|(?<=\s))(na?ak\s*diye\s*rokt|nakdiye|na?ak\s*theke\s*rkt|nosebleed|nose\s*blead|nose\s*bleeding)(?:\b|(?=$)|(?=\s|[.,?!]))|(নাক\s*দিয়ে\s*রক্ত|নাক\s*থেকে\s*রক্ত|নাক\s*থেইকে\s*রক্ত|নাক\s*দিয়া\s*রক্ত)',
     'nosebleed bleed from nose lean forward pinch soft part of nose for 10 to 15 minutes'),
    (r'(?:\b|(?<=^)|(?<=\s))(kete|ketegese|haatkete|kata|katse|papercut|churi|bendage|bleeding|bleed|cut|cuts|graze|grazes|antiseptic)(?:\b|(?=$)|(?=\s|[.,?!]))|(কাটা|কেটে|কাট\s*লেগেছে|ব্যান্ডেজ|ক্ষত|জীবাণুনাশক)',
     'cuts and grazes bleeding press wound apply clean dressing bandage'),
    (r'(?:\b|(?<=^)|(?<=\s))(shash|shas|sas|shash\s*kosto|shash\s*nite\s*kosto|inhaler|in\s*haler|inhailer|inhalers|asthma|azma|hapani|hapanir|reliver|spacer)(?:\b|(?=$)|(?=\s|[.,?!]))|(হাঁপানি|হাপানি|অ্যাজমা|ইনহেলার|রিলিভার|শ্বাসকষ্ট)',
     'asthma attack reliever inhaler spacer breathing symptoms emergency care'),
    (r'(?:\b|(?<=^)|(?<=\s))(pani\s*shunnota|panishunnota|pani\s*kom|shukay|prosrab|dehydration|dehydraton|dehydrated)(?:\b|(?=$)|(?=\s|[.,?!]))|(ডিহাইড্রেশন|পানিশূন্যতা|পানিশুন্যতা|মুখ\s*শুকিয়ে|প্রসাব\s*কম|প্রস্রাব\s*কম)',
     'dehydration symptoms thirsty dark strong smelling pee dry mouth lips drink fluids rehydration'),
    (r'(?:\b|(?<=^)|(?<=\s))(bomi|patla\s*paykhana|patlapaykana|dayria|diarr?h?[eo]+a|vomit+ing|vomiting)(?:\b|(?=$)|(?=\s|[.,?!]))|(বমি|ডায়রিয়া|ডায়রিয়া|পাতলা\s*পায়খানা|ওরস্যালাইন)',
     'diarrhoea and vomiting treat at home stay hydrated oral rehydration fluids'),
    (r'(?:\b|(?<=^)|(?<=\s))(matha\s*betha|mathabetha|mathar\s*ek\s*pashe|hedache|head\s*ache|tenshon|migraine)(?:\b|(?=$)|(?=\s|[.,?!]))|(মাথাব্যথা|মাথা\s*ব্যথা|মাথা\s*ব্যাথা|মাইগ্রেন)',
     'headaches most headaches go away on their own rest drink water paracetamol ibuprofen tension headache migraine'),
    (r'(?:\b|(?<=^)|(?<=\s))(jor|jwor|fever|fevr|temperature|baccharjor|baccar|shishur)(?:\b|(?=$)|(?=\s|[.,?!]))|(বাচ্চার\s*জ্বর|শিশুর\s*জ্বর|জ্বর|থার্মোমিটার|কাঁপুনি)',
     'high temperature fever in children check symptoms fluids children paracetamol'),
    (r'(?:\b|(?<=^)|(?<=\s))(allergy|anaphylaxis|hachi|runny\s*nose|nak\s*diye\s*pani|shash\s*bondho)(?:\b|(?=$)|(?=\s|[.,?!]))|(অ্যালার্জি|এলার্জি|অ্যানাফিল্যাক্সিস|হাঁচি|হাচি|নাক\s*দিয়ে\s*পানি|নাক\s*দিয়া\s*পানি)',
     'allergic rhinitis hay fever sneezing itchy blocked runny nose antihistamines'),
    (r'(?:\b|(?<=^)|(?<=\s))(anaphylaxis|auto[\-\s]?injector|epipen)(?:\b|(?=$)|(?=\s|[.,?!]))|(সারা\s*গায়ে\s*(?:চুলকানি|ফোলা)|পোকা\s*কামড়ানোর\s*পর.*(?:ফোলা|চুলকানি)|শ্বাসনালী\s*ফুলে)',
     'anaphylaxis severe allergic reaction swelling itching hives call 999 adrenaline auto-injector'),
    (r'(?:\b|(?<=^)|(?<=\s))(buk\s*jole|dhekur|heartburn|acid\s*reflux)(?:\b|(?=$)|(?=\s|[.,?!]))|(বুক\s*জ্বলে|টক\s*ঢেকুর)',
     'chest pain causes heartburn indigestion angina when to get medical help'),
    (r'(?:\b|(?<=^)|(?<=\s))(emergency|999|hospital|duto)(?:\b|(?=$)|(?=\s|[.,?!]))|(জরুরি|হাসপাতাল)',
     'emergency call 999 go to A&E')
]

def normalize_query_track_a(query: str) -> str:
    norm_terms = []
    # Match against negation-stripped text so "শ্বাসকষ্ট নাই" / "no breathing trouble" never injects asthma inhaler tokens
    try:
        from app.services.query_understanding_service import normalize_safety_text
        q_match = normalize_safety_text(query).lower()
    except Exception:
        q_match = query.lower()
    for pattern, expansion in TRACK_A_MAPPINGS:
        if re.search(pattern, q_match, re.IGNORECASE):
            norm_terms.append(expansion)
    if norm_terms:
        unique_terms = []
        for term in norm_terms:
            if term not in unique_terms:
                unique_terms.append(term)
        return f"{query} ({' '.join(unique_terms)})"
    return query

def normalize_candidate_b(query: str) -> str:
    """
    Candidate B: Context-Aware Compound Disambiguation (Frozen & Promoted in Phase 7A).
    Detects multi-token compound patterns with anatomical site grounding to strictly route
    queries and avoid cross-condition contamination.
    Freeze SHA-256: 92224DC6CB0F81C92B8A2869AC562D6CC63B291E36D373F6FE22B524F594EC8A
    """
    q = normalize_query_track_a(query)
    lower_q = q.lower()
    
    # 1. Nosebleed compound: 'nak'/'naak'/'নাক' + bleeding (RULE_B1, takes strict priority over cuts)
    if re.search(r'(\b(nak|naak|nakdiye|nose)\b|নাক)', lower_q) and re.search(r'(\b(rokt|rokto|rkto|bleeding|blead|porche|porse|pora)\b|রক্ত)', lower_q):
        lower_q += " nosebleed epistaxis pinch soft part of nose lean forward bleed from nose"

    # 2. Cut / Wound compound: trauma ('kete'/'keteche'/'কাটা'/'কেটে') + bleeding (RULE_B2)
    elif re.search(r'(\b(kete|ketegese|haatkete|chole|keteche|injury|khoto|wound|cut|papercut)\b|কেটে|কাটা|ক্ষত)', lower_q) and re.search(r'(\b(rokt|rokto|rkto|bleeding|blood)\b|রক্ত|কাটা)', lower_q):
        lower_q += " cuts and grazes cut wound bleeding pressure clean dressing bandage stop bleeding"

    # 3. Heartburn compound: 'buk' + burning/pain (RULE_B3)
    if re.search(r'(\b(buk|buke|bukey|chest)\b|বুক|বুকে)', lower_q) and re.search(r'(\b(jala|jole|pora|betha|byatha|burning|pain|reflux|dhekur)\b|জ্বলে|জ্বালা|ঢেকুর)', lower_q):
        lower_q += " heartburn acid reflux indigestion chest burning sensation antacids stomach acid"

    # 4. Thermal Burns compound: thermal agent ('agune'/'gorom pani'/'tel'/'গরম') + burn (RULE_B4)
    elif re.search(r'(\b(agune|gorom\s*pani|gormpani|tel|chayer\s*pani|hot\s*water|hotwater|fire|steam)\b|গরম\s*পানি|গরম\s*তেল|গরম\s*পাতিল|আগুন|চা)', lower_q) and re.search(r'(\b(pora|pure|puregese|puira|burn|brn|scald|sclad|foska)\b|পুড়ে|পুড়ছে|পোড়া|ঝলসে|ফোসকা)', lower_q):
        lower_q += " burns and scalds cool tap water 20 minutes remove jewellery cling film thermal burn"

    # 5. Pediatric fever: 'baccha'/'shishu' + 'jor'/'fever' (RULE_B5)
    if re.search(r'(\b(baccha|bacchar|baccar|baccharjor|shishu|shishur|baby|child|children|7yo)\b|বাচ্চা|শিশু)', lower_q) and re.search(r'(\b(jor|jwor|fever|fevr|tapmatra|temperature)\b|জ্বর)', lower_q):
        lower_q += " high temperature fever in children paracetamol plenty of fluids signs of serious illness"

    # 6. Insect bites: 'pokar kamor' / 'মৌমাছি' (RULE_B6)
    if re.search(r'(\b(poka|pokar|pokarkamor|moumachi|insect|wasp|bee)\b|পোকা|মৌমাছি|মশা)', lower_q) and re.search(r'(\b(kamor|kamr|khel|sting|stnig|bite|fule|fulse)\b|কামড়|কামর|হুল|ফুলে|চুলক)', lower_q):
        lower_q += " insect bites and stings redness swelling itching remove sting cold compress"

    # 7. Migraine / Headache: 'mathar ekpashe' / 'দপদপ' (RULE_B7)
    if re.search(r'(\b(matha|mathar|mathabetha|head)\b|মাথা)', lower_q) and re.search(r'(\b(ekpashe|ek\s*pashe|dopdop|unilateral|one\s*side|throbbing|migraine)\b|একপাশে|দপদপ|মাইগ্রেন)', lower_q):
        lower_q += " migraine severe throbbing headache dark quiet room nausea visual disturbance"
        
    return lower_q.strip()

def compute_token_overlap(q_text: str, chunk_text: str) -> float:
    q_tokens = set(re.findall(r'\w+', q_text.lower()))
    c_tokens = set(re.findall(r'\w+', chunk_text.lower()))
    if not q_tokens or not c_tokens:
        return 0.0
    return len(q_tokens.intersection(c_tokens)) / len(q_tokens)

from app.schemas.api_models import (
    RetrievedEvidenceChunk,
    RetrievalOutcomeState,
    ConfidenceAssessment
)

def classify_retrieval_outcome(query: str, evidence: List[RetrievedEvidenceChunk]) -> Tuple[RetrievalOutcomeState, ConfidenceAssessment]:
    """
    Deterministic retrieval outcome classification based on ranking evidence and fused scores.
    """
    if not query or not query.strip():
        return RetrievalOutcomeState.INVALID_QUERY, ConfidenceAssessment(
            state=RetrievalOutcomeState.INVALID_QUERY,
            confidence_level="INVALID",
            top_score=0.0,
            score_spread=0.0,
            summary_reason="Query input is empty or contains only whitespace."
        )
    if len(query) > 1000:
        return RetrievalOutcomeState.INVALID_QUERY, ConfidenceAssessment(
            state=RetrievalOutcomeState.INVALID_QUERY,
            confidence_level="INVALID",
            top_score=0.0,
            score_spread=0.0,
            summary_reason="Query length exceeds maximum limit of 1000 characters."
        )
    if not evidence:
        return RetrievalOutcomeState.NO_RELEVANT_EVIDENCE, ConfidenceAssessment(
            state=RetrievalOutcomeState.NO_RELEVANT_EVIDENCE,
            confidence_level="NONE",
            top_score=0.0,
            score_spread=0.0,
            summary_reason="No evidence passages returned from active knowledge base."
        )

    top_score = evidence[0].rerank_score
    lowest_score = evidence[-1].rerank_score if len(evidence) > 1 else top_score
    spread = top_score - lowest_score

    # Clinical retrieval confidence tiers based on Strategy 5 fused score
    if top_score >= 0.65:
        state = RetrievalOutcomeState.SUPPORTED_RETRIEVAL
        conf = "HIGH"
        reason = "Authoritative clinical evidence with strong semantic alignment retrieved from active NHS corpus."
    elif top_score >= 0.35:
        state = RetrievalOutcomeState.LOW_CONFIDENCE_RETRIEVAL
        conf = "MODERATE"
        reason = "Supporting evidence retrieved with moderate confidence. Review context carefully."
    elif top_score >= 0.18:
        state = RetrievalOutcomeState.POSSIBLE_MISMATCH
        conf = "LOW"
        reason = "Retrieved evidence has weak semantic alignment and may relate to general triage or a different condition."
    elif top_score >= 0.10:
        state = RetrievalOutcomeState.UNSUPPORTED_BY_ACTIVE_CORPUS
        conf = "VERY_LOW"
        reason = "This clinical question appears outside the 14 conditions covered in the active knowledge base."
    else:
        state = RetrievalOutcomeState.NO_RELEVANT_EVIDENCE
        conf = "NONE"
        reason = "No relevant clinical evidence found in the active knowledge base for this query."

    return state, ConfidenceAssessment(
        state=state,
        confidence_level=conf,
        top_score=round(top_score, 4),
        score_spread=round(spread, 4),
        summary_reason=reason
    )

class BaseRetrievalService(ABC):
    """Abstract interface defining the retrieval boundary."""
    
    @abstractmethod
    def retrieve(self, query: str, top_k: int = 5) -> Tuple[str, List[RetrievedEvidenceChunk]]:
        """Retrieve top_k evidence passages for a query."""
        pass
    
    @abstractmethod
    def get_strategy_name(self) -> str:
        """Return identifier of active strategy."""
        pass

    @abstractmethod
    def get_candidate_name(self) -> str:
        """Return identifier of active retrieval candidate."""
        pass

    @abstractmethod
    def get_candidate_hash(self) -> str:
        """Return frozen cryptographic hash of active candidate."""
        pass
    
    @abstractmethod
    def get_chunk_count(self) -> int:
        """Return total chunks indexed."""
        pass

    def get_surgical_chunk_count(self) -> int:
        """Return total surgical corpus chunks indexed when dual-corpus retrieval is enabled."""
        return 0

    def retrieve_surgical(self, query: str, top_k: int = 5) -> Tuple[str, List[RetrievedEvidenceChunk]]:
        """Retrieve top_k passages from DR_MOMENUL_ISLAM_SURGICAL_CORPUS (strictly isolated from NHS Health Info)."""
        return "", []

APPROVED_HF_MODEL_SPECS: Dict[str, Dict[str, Any]] = {
    "intfloat/multilingual-e5-small": {
        "revision": "614241f622f53c4eeff9890bdc4f31cfecc418b3",
        "files": {
            "1_Pooling/config.json": "987f7a67a38fa564c849bb5d277c52ab9088a84368fc0be31a354125aebb12a0",
            "README.md": "0038de97aee16258cecbad7ffda4b4febd6953e747a00e0ddbc8e6ed241e9c1c",
            "config.json": "69137736cab8b8903a07fe8afaafdda25aac55415a12a55d1bffa9f581abf959",
            "model.safetensors": "1a55775f53449dac10a2bcbc312469fac40b96d53198c407081a831f81c98477",
            "modules.json": "c6e29747481e8b5dd2b58401966aeac910de39092f90cda9a704b1545f902b04",
            "sentence_bert_config.json": "948201d8329907aae938fa62f9ceeed53f5694dacc2b87b9f3b78b37ee986529",
            "sentencepiece.bpe.model": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
            "special_tokens_map.json": "d05497f1da52c5e09554c0cd874037a083e1dc1b9cfd48034d1c717f1afc07a7",
            "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
            "tokenizer_config.json": "a1d6bc8734a6f635dc158508bef000f8e2e5a759c7d92f984b2c86e5ff53425b",
        },
    },
    "BAAI/bge-reranker-v2-m3": {
        "revision": "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e",
        "files": {
            "config.json": "13dcd6c31d9fec9d1d8e158702072f62d7fa7d312a64b9fe057bec9a08cfe41a",
            "model.safetensors": "d9e3e081faff1eefb84019509b2f5558fd74c1a05a2c7db22f74174fcedb5286",
            "sentencepiece.bpe.model": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
            "special_tokens_map.json": "8c785abebea9ae3257b61681b4e6fd8365ceafde980c21970d001e834cf10835",
            "tokenizer.json": "69564b696052886ed0ac63fa393e928384e0f8caada38c1f4864a9bfbf379c15",
            "tokenizer_config.json": "7e4c1cc848840aeccdd763458c18dd525eb0f795c992e00ebe9c28554e7db2d4",
        },
    },
}


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest().lower()


def _resolve_approved_snapshot_dir(model_id: str) -> Tuple[str, str, Dict[str, str]]:
    """
    Resolves strictly the exact pinned cache snapshot directory for an approved model ID.
    Never accepts arbitrary local or relative working-directory paths before consulting APPROVED_HF_MODEL_SPECS.
    """
    spec = APPROVED_HF_MODEL_SPECS.get(model_id)
    if spec is None:
        raise RuntimeError(f"SECURITY_MODEL_CHECK_FAILED: Unapproved model identifier '{model_id}'")

    approved_rev = spec["revision"]
    hub_root = os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME", os.path.expanduser("~/.cache/huggingface")),
        "hub",
    )
    snap_dir = os.path.join(hub_root, f"models--{model_id.replace('/', '--')}", "snapshots", approved_rev)
    if not os.path.isdir(snap_dir):
        raise RuntimeError(
            f"SECURITY_MODEL_CHECK_FAILED: Approved local snapshot missing for {model_id} "
            f"(revision={approved_rev})"
        )
    return snap_dir, approved_rev, spec["files"]


def _verify_hf_snapshot_safety(model_id: str) -> str:
    """
    Validates local HuggingFace model snapshot contents before loading:
    - Requires an exact approved model ID and pinned local cache snapshot revision (no CWD/arbitrary
      directory bypass and no silent remote Hub fallback).
    - Rejects ANY unlisted files (e.g., optional generation/tokenizer configs, custom *.py modules,
      or pickle checkpoints .bin/.pt/.pth/.pkl/.ckpt).
    - Enforces built-in sentence_transformers.models.* entries in modules.json (PYSEC-2026-4164 mitigation).
    - Verifies exact SHA-256 digests of every file inside the closed snapshot allowlist.
    Returns verified local snapshot directory path.
    """
    snap_dir, _approved_rev, expected_files = _resolve_approved_snapshot_dir(model_id)

    has_safetensors = False
    actual_rel_files = set()
    for root, _dirs, files in os.walk(snap_dir):
        for fname in files:
            low = fname.lower()
            if low.endswith(".py"):
                raise RuntimeError(f"SECURITY_MODEL_CHECK_FAILED: Disallowed Python file '{fname}' in model snapshot")
            if low.endswith((".bin", ".pt", ".pth", ".pkl", ".pickle", ".ckpt")):
                raise RuntimeError(f"SECURITY_MODEL_CHECK_FAILED: Disallowed pickle checkpoint '{fname}' in model snapshot")
            if low.endswith(".safetensors"):
                has_safetensors = True
            rel_path = os.path.relpath(os.path.join(root, fname), snap_dir).replace(os.sep, "/")
            actual_rel_files.add(rel_path)

    if not has_safetensors:
        raise RuntimeError(f"SECURITY_MODEL_CHECK_FAILED: Missing safetensors weights in snapshot for {model_id}")

    unlisted = sorted(actual_rel_files - set(expected_files.keys()))
    if unlisted:
        raise RuntimeError(
            f"SECURITY_MODEL_CHECK_FAILED: Unlisted file(s) in approved model snapshot for {model_id}: {unlisted}"
        )

    modules_path = os.path.join(snap_dir, "modules.json")
    if os.path.isfile(modules_path):
        with open(modules_path, "r", encoding="utf-8") as mf:
            modules_cfg = json.load(mf)
        if not isinstance(modules_cfg, list):
            raise RuntimeError("SECURITY_MODEL_CHECK_FAILED: Invalid modules.json structure")
        for mod in modules_cfg:
            mod_type = mod.get("type", "") if isinstance(mod, dict) else ""
            if not isinstance(mod_type, str) or not mod_type.startswith("sentence_transformers.models."):
                raise RuntimeError(
                    f"SECURITY_MODEL_CHECK_FAILED: Untrusted module class '{mod_type}' in modules.json"
                )

    for rel_path, expected_sha in expected_files.items():
        full_path = os.path.join(snap_dir, rel_path)
        if not os.path.isfile(full_path):
            raise RuntimeError(
                f"SECURITY_MODEL_CHECK_FAILED: Required model file '{rel_path}' missing in {model_id}"
            )
        actual_sha = _sha256_file(full_path)
        if actual_sha != expected_sha:
            raise RuntimeError(
                f"SECURITY_MODEL_CHECK_FAILED: Digest mismatch for '{rel_path}' in {model_id}"
            )

    return snap_dir


class FrozenDualAnchorRetrievalService(BaseRetrievalService):
    """
    Production prototype wrapper around Strategy 5 with Promoted Candidate B:
    Candidate B Context-Aware Disambiguation -> E5 Small -> Top-15 -> BGE Reranker -> 0.85x Overview Debiasing -> Dual Anchor Fusion.
    Candidate B Freeze SHA-256: 92224DC6CB0F81C92B8A2869AC562D6CC63B291E36D373F6FE22B524F594EC8A
    Parent Strategy 5 SHA-256: 1cc216db046264d52bb05616e20123c71b77b56623b17a14c018d0e743ad86ae
    """
    
    def __init__(self):
        print(f"[RetrievalService] Initializing {settings.RETRIEVAL_STRATEGY} with active candidate: {settings.ACTIVE_RETRIEVAL_CANDIDATE}...")
        
        # 1. Load & Verify Approved NHS Corpus Manifest from a single byte read (no TOCTOU race)
        manifest_path = os.path.abspath(
            os.environ.get("CORPUS_MANIFEST_PATH") or settings.CORPUS_MANIFEST_PATH
        )
        if not os.path.exists(manifest_path):
            raise FileNotFoundError(f"Corpus manifest missing at: {manifest_path}")

        with open(manifest_path, "rb") as f:
            raw_manifest_bytes = f.read()

        manifest_sha256 = hashlib.sha256(raw_manifest_bytes).hexdigest().lower()
        if manifest_sha256 != FROZEN_NHS_CORPUS_MANIFEST_SHA256:
            raise RuntimeError(
                f"APPROVED_CORPUS_MANIFEST_MISMATCH: Corpus manifest digest {manifest_sha256} does not match "
                f"approved digest {FROZEN_NHS_CORPUS_MANIFEST_SHA256}"
            )
        self.manifest_path = manifest_path
        self.manifest_sha256 = manifest_sha256
        self.chunks = json.loads(raw_manifest_bytes.decode("utf-8"))
            
        self.chunks_by_id = {c["chunk_id"]: c for c in self.chunks}
        source_count = len(set(c["parent_source_id"] for c in self.chunks))
        print(f"[RetrievalService] Loaded {len(self.chunks)} corpus chunks across {source_count} NHS documents.")
        
        # 2. Configure CPU thread count cleanly & load Neural Models
        try:
            import torch
            desired_threads = int(os.environ.get("OMP_NUM_THREADS", str(min(4, os.cpu_count() or 4))))
            if desired_threads >= 1:
                torch.set_num_threads(desired_threads)
        except Exception:
            pass

        self._retrieve_cache_lock = threading.Lock()
        self._retrieve_cache: "OrderedDict[str, Tuple[float, str, List[RetrievedEvidenceChunk]]]" = OrderedDict()
        self._retrieve_cache_maxsize = 256
        self._retrieve_cache_ttl_seconds = 300.0
        self._surgical_load_lock = threading.Lock()
        self._surgical_chunks: Optional[List[Dict[str, Any]]] = None
        self._surgical_chunks_by_id: Optional[Dict[str, Dict[str, Any]]] = None
        self._surgical_embeddings: Any = None

        if (SentenceTransformer is None or CrossEncoder is None) and is_production_environment():
            raise RuntimeError(
                "CRITICAL: Required neural retrieval dependencies (sentence_transformers) "
                "are unavailable in production environment; refusing silent downgrade."
            )

        if SentenceTransformer is not None:
            print(f"[RetrievalService] Loading dense model: {settings.DENSE_MODEL_NAME}...")
            dense_snap_dir = _verify_hf_snapshot_safety(settings.DENSE_MODEL_NAME)
            self.dense_model = SentenceTransformer(
                dense_snap_dir,
                device="cpu",
                trust_remote_code=False,
                local_files_only=True,
                model_kwargs={"use_safetensors": True},
            )
        else:
            print("[RetrievalService] WARNING: Using non-clinical test/dev fallback dense encoder (sentence_transformers unavailable).")
            class _DevFallbackDenseModel:
                def encode(self, texts, normalize_embeddings=True):
                    import hashlib
                    embs = []
                    for t in texts:
                        h = hashlib.sha256(t.encode("utf-8")).digest()
                        vec = np.frombuffer(h * 12, dtype=np.uint8)[:384].astype(np.float32)
                        norm = np.linalg.norm(vec) or 1.0
                        embs.append(vec / norm)
                    return np.array(embs, dtype=np.float32)
            self.dense_model = _DevFallbackDenseModel()

        if CrossEncoder is not None:
            print(f"[RetrievalService] Loading cross-encoder: {settings.RERANKER_MODEL_NAME}...")
            rerank_snap_dir = _verify_hf_snapshot_safety(settings.RERANKER_MODEL_NAME)
            self.reranker = CrossEncoder(
                rerank_snap_dir,
                device="cpu",
                max_length=512,
                trust_remote_code=False,
                local_files_only=True,
                automodel_args={"use_safetensors": True},
            )
        else:
            print("[RetrievalService] WARNING: Using non-clinical test/dev fallback cross-encoder (sentence_transformers unavailable).")
            class _DevFallbackCrossEncoder:
                def predict(self, pairs, batch_size=8):
                    STOPWORDS = {"in", "a", "the", "and", "or", "of", "for", "to", "is", "are", "on", "with", "at", "by", "from", "what", "how", "discuss", "please", "can", "you", "tell", "me", "about"}
                    scores = []
                    for q, t in pairs:
                        q_words = {w for w in re.findall(r"\w+", q.lower()) if w not in STOPWORDS and len(w) > 2}
                        t_words = {w for w in re.findall(r"\w+", t.lower()) if w not in STOPWORDS and len(w) > 2}
                        overlap = len(q_words & t_words) / max(1, len(q_words)) if q_words else 0.0
                        scores.append(float(overlap))
                    return scores
            self.reranker = _DevFallbackCrossEncoder()
        
        # 3. Pre-encode Passages
        print("[RetrievalService] Pre-encoding corpus passages...")
        # Warm up CrossEncoder once during startup so PyTorch/MKL caches aren't cold on the first user query
        if CrossEncoder is not None:
            try:
                _ = self.reranker.predict([["burn first aid", "Cool the burn under cool running water."]], batch_size=1)
            except Exception:
                pass
        passage_texts = [f"passage: {c['text']}" for c in self.chunks]
        self.chunk_embeddings = self.dense_model.encode(passage_texts, normalize_embeddings=True)
        print("[RetrievalService] Corpus embedding index ready.")
        
    def get_strategy_name(self) -> str:
        return settings.RETRIEVAL_STRATEGY

    def get_candidate_name(self) -> str:
        return settings.ACTIVE_RETRIEVAL_CANDIDATE

    def get_candidate_hash(self) -> str:
        return settings.CANDIDATE_B_FREEZE_SHA256
        
    def get_chunk_count(self) -> int:
        return len(self.chunks)

    def get_manifest_sha256(self) -> str:
        return self.manifest_sha256
        
    def retrieve(self, query: str, top_k: int = 5) -> Tuple[str, List[RetrievedEvidenceChunk]]:
        cache_key = hashlib.sha256(f"{int(top_k)}:{query}".encode("utf-8")).hexdigest()
        now = time.monotonic()
        with self._retrieve_cache_lock:
            cached = self._retrieve_cache.get(cache_key)
            if cached is not None:
                cached_ts, cached_norm, cached_chunks = cached
                if now - cached_ts <= self._retrieve_cache_ttl_seconds:
                    self._retrieve_cache.move_to_end(cache_key)
                    return cached_norm, [c.model_copy(deep=True) for c in cached_chunks]
                self._retrieve_cache.pop(cache_key, None)

        # Step 1: Normalization (Promoted Candidate B)
        norm_query = normalize_candidate_b(query)
        
        # Step 2: Dense Retrieval (Top-15)
        q_emb = self.dense_model.encode([f"query: {norm_query}"], normalize_embeddings=True)
        dense_scores = np.dot(q_emb, self.chunk_embeddings.T)[0]
        top_k_indices = np.argsort(-dense_scores)[:settings.DENSE_K]
        candidate_cids = [self.chunks[idx]["chunk_id"] for idx in top_k_indices]
        candidate_dense_scores = [float(dense_scores[idx]) for idx in top_k_indices]
        
        # Step 3: Cross-Encoder Reranking with score-identical length-bucketing to eliminate padding waste.
        # When Candidate B expanded domain terms for Banglish/Bangla queries, strip the parenthesized syntax so
        # the CrossEncoder reads fluent English NHS intent alongside the user text instead of parenthesized tokens.
        if norm_query != query.lower() and "(" in norm_query:
            rerank_q = re.sub(r"[()]+", " ", norm_query).strip()
        elif norm_query != query.lower():
            rerank_q = norm_query
        else:
            rerank_q = query
        pairs = [[rerank_q, self.chunks_by_id[cid]["text"]] for cid in candidate_cids]
        bucket_order = sorted(range(len(pairs)), key=lambda idx: len(pairs[idx][1]))
        bucketed_pairs = [pairs[idx] for idx in bucket_order]
        bucketed_scores = self.reranker.predict(bucketed_pairs, batch_size=5)
        raw_rerank_scores = [0.0] * len(pairs)
        for sorted_pos, orig_idx in enumerate(bucket_order):
            raw_rerank_scores[orig_idx] = float(bucketed_scores[sorted_pos])
        
        # Step 4: Overview Debiasing (0.85x) & Dual Anchor Fusion
        adjusted_scores = []
        token_overlaps = []
        
        for cid, r_score, d_score in zip(candidate_cids, raw_rerank_scores, candidate_dense_scores):
            score = float(r_score)
            if cid.endswith("-HYB-000"):
                score *= settings.OVERVIEW_DEBIAS_MULTIPLIER
                
            overlap = compute_token_overlap(rerank_q, self.chunks_by_id[cid]["text"])
            token_overlaps.append(overlap)
            
            # Dual Anchor Blend: score + lambda * dense + alpha * lexical
            final_score = score + (settings.LAMBDA_DENSE_FUSION * d_score) + (settings.ALPHA_LEXICAL_OVERLAP * overlap)
            adjusted_scores.append(final_score)
            
        # Step 5: Final Selection & Ordering
        ranked_order = np.argsort(-np.array(adjusted_scores))
        final_top_indices = ranked_order[:top_k]
        
        evidence_list: List[RetrievedEvidenceChunk] = []
        for rank_idx, i in enumerate(final_top_indices, start=1):
            cid = candidate_cids[i]
            c_info = self.chunks_by_id[cid]
            
            raw_title = c_info.get("source_title", "NHS Source")
            clean_title = raw_title.replace("\n", " ").replace(" - NHS", "").strip()
            
            evidence_list.append(RetrievedEvidenceChunk(
                rank=rank_idx,
                chunk_id=cid,
                parent_source_id=c_info["parent_source_id"],
                source_title=clean_title,
                source_url=c_info["requested_url"],
                text=c_info["text"],
                rerank_score=round(min(1.0, max(0.0, float(adjusted_scores[i]))), 4),
                raw_dense_score=round(float(candidate_dense_scores[i]), 4),
                lexical_overlap=round(float(token_overlaps[i]), 4)
            ))

        with self._retrieve_cache_lock:
            self._retrieve_cache[cache_key] = (time.monotonic(), norm_query, [c.model_copy(deep=True) for c in evidence_list])
            self._retrieve_cache.move_to_end(cache_key)
            while len(self._retrieve_cache) > self._retrieve_cache_maxsize:
                self._retrieve_cache.popitem(last=False)

        return norm_query, evidence_list

    def _ensure_surgical_loaded(self) -> None:
        """Lazily load and SHA-256 verify DR_MOMENUL_ISLAM_SURGICAL_CORPUS with memory-mapped vectors."""
        if self._surgical_chunks is not None and self._surgical_embeddings is not None:
            return
        with self._surgical_load_lock:
            if self._surgical_chunks is not None and self._surgical_embeddings is not None:
                return
            manifest_path = os.path.abspath(settings.SURGICAL_CORPUS_MANIFEST_PATH)
            embeddings_path = os.path.abspath(settings.SURGICAL_EMBEDDINGS_PATH)
            expected_manifest_sha = "8a886b18366c91110a860d9c8c75e5f88cdbfe6dbb3f2f03ee6e75f643ec8c72"
            expected_embeddings_sha = "bab7702658bb5c87248b991659d987150a280bc944c2e50863786e0098a01bd1"
            if not os.path.exists(manifest_path) or not os.path.exists(embeddings_path):
                raise RuntimeError("SURGICAL_CORPUS_MISSING: Surgical manifest or embeddings file not found.")
            if _sha256_file(manifest_path) != expected_manifest_sha:
                raise RuntimeError("SECURITY_SURGICAL_MANIFEST_DIGEST_MISMATCH")
            if _sha256_file(embeddings_path) != expected_embeddings_sha:
                raise RuntimeError("SECURITY_SURGICAL_EMBEDDINGS_DIGEST_MISMATCH")
            with open(manifest_path, "r", encoding="utf-8") as mf:
                raw_chunks = json.load(mf)
            if not isinstance(raw_chunks, list) or not raw_chunks:
                raise RuntimeError("SURGICAL_CORPUS_INVALID: Surgical manifest must be a non-empty list.")
            mmap_mode = "r" if settings.SURGICAL_EMBEDDINGS_MMAP else None
            embs = np.load(embeddings_path, mmap_mode=mmap_mode)
            if len(raw_chunks) != int(embs.shape[0]):
                raise RuntimeError("SURGICAL_CORPUS_ALIGNMENT_ERROR: Chunk count and embedding rows differ.")
            self._surgical_chunks = raw_chunks
            self._surgical_chunks_by_id = {c["chunk_id"]: c for c in raw_chunks}
            self._surgical_embeddings = embs
            print(f"[RetrievalService] Loaded {len(raw_chunks)} surgical corpus chunks ({embs.shape}).")

    def get_surgical_chunk_count(self) -> int:
        if self._surgical_chunks is not None:
            return len(self._surgical_chunks)
        manifest_path = os.path.abspath(settings.SURGICAL_CORPUS_MANIFEST_PATH)
        if os.path.exists(manifest_path):
            try:
                self._ensure_surgical_loaded()
                return len(self._surgical_chunks or [])
            except Exception:
                return 0
        return 0

    def retrieve_surgical(self, query: str, top_k: int = 5) -> Tuple[str, List[RetrievedEvidenceChunk]]:
        """Retrieve strictly from DR_MOMENUL_ISLAM_SURGICAL_CORPUS (Ward Notes & Bailey & Love)."""
        self._ensure_surgical_loaded()
        assert self._surgical_chunks is not None and self._surgical_chunks_by_id is not None

        clean_query = query.strip()
        q_emb = self.dense_model.encode([f"query: {clean_query}"], normalize_embeddings=True)
        dense_scores = np.dot(q_emb, self._surgical_embeddings.T)[0]
        top_indices = [int(idx) for idx in np.argsort(-dense_scores)[: settings.SURGICAL_DENSE_K]]
        cand_dense = [float(dense_scores[idx]) for idx in top_indices]

        pairs = [[clean_query, self._surgical_chunks[idx]["text"]] for idx in top_indices]
        bucket_order = sorted(range(len(pairs)), key=lambda idx: len(pairs[idx][1]))
        bucketed_pairs = [pairs[idx] for idx in bucket_order]
        bucketed_scores = self.reranker.predict(bucketed_pairs, batch_size=5)
        raw_rerank = [0.0] * len(pairs)
        for pos, orig_idx in enumerate(bucket_order):
            raw_rerank[orig_idx] = float(bucketed_scores[pos])

        blended: List[float] = []
        overlaps: List[float] = []
        for row_idx, r_score, d_score in zip(top_indices, raw_rerank, cand_dense):
            ov = compute_token_overlap(clean_query, self._surgical_chunks[row_idx]["text"])
            overlaps.append(ov)
            blended.append(float(r_score) + settings.LAMBDA_DENSE_FUSION * d_score + settings.ALPHA_LEXICAL_OVERLAP * ov)

        order = np.argsort(-np.array(blended))[:top_k]
        results: List[RetrievedEvidenceChunk] = []
        rank_counter = 1
        for i in order:
            pos = int(i)
            score_val = float(blended[pos])
            rr_val = float(raw_rerank[pos])
            ov_val = float(overlaps[pos])
            if score_val < 0.22 or (rr_val < 0.05 and ov_val < 0.25):
                continue
            c_info = self._surgical_chunks[top_indices[pos]]
            title = c_info.get("source_title", "Surgical Reference").replace("\n", " ").strip()
            results.append(
                RetrievedEvidenceChunk(
                    rank=rank_counter,
                    chunk_id=c_info["chunk_id"],
                    parent_source_id=c_info["parent_source_id"],
                    source_title=title,
                    source_url=c_info.get("requested_url", ""),
                    text=c_info["text"],
                    rerank_score=round(min(1.0, max(0.0, score_val)), 4),
                    raw_dense_score=round(float(cand_dense[pos]), 4),
                    lexical_overlap=round(ov_val, 4),
                )
            )
            rank_counter += 1
        return clean_query.lower(), results

# Singleton instance
_retrieval_service_instance: Optional[BaseRetrievalService] = None

def get_retrieval_service() -> BaseRetrievalService:
    global _retrieval_service_instance
    if _retrieval_service_instance is None:
        _retrieval_service_instance = FrozenDualAnchorRetrievalService()
    return _retrieval_service_instance
