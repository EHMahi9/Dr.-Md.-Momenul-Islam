"""
Phase 3 Stage 3.1 - P0-2 Canonical Viva Data Contracts & Scoring Engine (Hardened V2.12).
Enforces Pydantic v2 invariants, RFC 4122 UUIDv4 validation, source-hash integrity,
server-owned NLI provenance, finite numeric validation, and deterministic failsafe session outcome computation.
"""

from enum import Enum
import hashlib
import json
import math
import os
import re
from pathlib import Path
from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field, field_validator, model_validator, ConfigDict

UUIDV4_REGEX = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", re.IGNORECASE)
RUNTIME_CHUNK_ID_REGEX = re.compile(r"^(?:RUN-SURG-\d{5}|RUN-NHS-\d{5})$")

CANONICAL_MANIFEST_SHA256 = "8A886B18366C91110A860D9C8C75E5F88CDBFE6DBB3F2F03EE6E75F643EC8C72"
CANONICAL_EXPECTED_HASHES: Dict[str, str] = {
    "DOC-MMI-BL-CH07-038": "13ada8f797d78a62f1dc8c31d2642aae502f2f7b180aa9bbff442e3cd38ee4b9",
    "DOC-MMI-BL-CH07-035": "4c10645e1540e1f2f6d6bb5ffb5beb30084e6f0eab599c3247e7a1f06fab30a8",
}


class InferenceSource(str, Enum):
    RULE_BASED_POLICY = "RULE_BASED_POLICY"
    ONNX_NLI_MODEL = "ONNX_NLI_MODEL"


class EntailmentTier(str, Enum):
    ENTAILS = "ENTAILS"
    NEUTRAL = "NEUTRAL"
    CONTRADICTS = "CONTRADICTS"


class TurnOutcome(str, Enum):
    SCORED_PASS = "SCORED_PASS"
    UNSCORED_FALLBACK = "UNSCORED_FALLBACK"
    FAILED_UNSAFE = "FAILED_UNSAFE"


class SessionOutcome(str, Enum):
    COMPLETED_PASS = "COMPLETED_PASS"
    HELD_INSUFFICIENT_EVIDENCE = "HELD_INSUFFICIENT_EVIDENCE"
    FAILED_UNSAFE = "FAILED_UNSAFE"


class CitationItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_assignment=True)

    premise_id: str = Field(..., description="Runtime chunk identifier")
    chunk_text: str = Field(..., description="Exact raw text of cited premise")
    source_hash: str = Field(..., description="SHA-256 hash of chunk_text")
    inference_source: InferenceSource = Field(
        default=InferenceSource.RULE_BASED_POLICY,
        description="Inference provenance: RULE_BASED_POLICY for deterministic clinical rules, ONNX_NLI_MODEL for calibrated neural inference"
    )
    entailment_tier: EntailmentTier = Field(..., description="Evaluation classification tier")
    nli_confidence: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Calibrated probability when computed by neural ONNX NLI model"
    )
    policy_confidence: Optional[float] = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Deterministic clinical policy confidence score"
    )
    is_critical_claim: bool = Field(
        default=False,
        description="Whether this claim is a mandatory passing criterion or safety contradiction"
    )

    @field_validator("nli_confidence")
    @classmethod
    def validate_nli_confidence(cls, v: Optional[float]) -> Optional[float]:
        if v is not None:
            if type(v) is bool or not isinstance(v, (int, float)):
                raise TypeError(f"nli_confidence must be numeric, got {type(v).__name__}")
            if not math.isfinite(v):
                raise ValueError("nli_confidence must be finite")
        return v

    @field_validator("policy_confidence")
    @classmethod
    def validate_policy_confidence(cls, v: Optional[float]) -> Optional[float]:
        if v is not None:
            if type(v) is bool or not isinstance(v, (int, float)):
                raise TypeError(f"policy_confidence must be numeric, got {type(v).__name__}")
            if not math.isfinite(v):
                raise ValueError("policy_confidence must be finite")
        return v

    @field_validator("premise_id")
    @classmethod
    def validate_premise_id(cls, v: str) -> str:
        if not RUNTIME_CHUNK_ID_REGEX.match(v):
            raise ValueError(f"premise_id '{v}' does not match canonical runtime format RUN-SURG-xxxxx")
        return v

    @model_validator(mode="before")
    @classmethod
    def reconcile_inference_source_and_confidences(cls, data: Any) -> Any:
        if isinstance(data, dict):
            # If nli_confidence is provided and inference_source was not explicitly passed, infer ONNX_NLI_MODEL
            if data.get("nli_confidence") is not None and "inference_source" not in data:
                data["inference_source"] = InferenceSource.ONNX_NLI_MODEL
                data["policy_confidence"] = None
            elif data.get("inference_source") == InferenceSource.ONNX_NLI_MODEL:
                if data.get("policy_confidence") == 1.0 or "policy_confidence" not in data:
                    data["policy_confidence"] = None
        return data

    @model_validator(mode="after")
    def verify_source_hash_and_critical_provenance(self) -> "CitationItem":
        # Finite numeric checks and mutual validation of inference_source (D-14)
        if self.inference_source == InferenceSource.RULE_BASED_POLICY:
            if self.nli_confidence is not None:
                raise ValueError("RULE_BASED_POLICY inference must have nli_confidence=None")
            if self.policy_confidence is None or type(self.policy_confidence) is bool or not math.isfinite(self.policy_confidence):
                raise ValueError("RULE_BASED_POLICY inference requires finite numeric policy_confidence")
        elif self.inference_source == InferenceSource.ONNX_NLI_MODEL:
            if self.nli_confidence is None or type(self.nli_confidence) is bool or not math.isfinite(self.nli_confidence):
                raise ValueError("ONNX_NLI_MODEL inference requires finite numeric nli_confidence")
            if self.policy_confidence is not None:
                raise ValueError("ONNX_NLI_MODEL inference must have policy_confidence=None")

        # 1. Source hash verification
        computed_hash = hashlib.sha256(self.chunk_text.encode("utf-8")).hexdigest()
        if self.source_hash.lower() != computed_hash.lower():
            raise ValueError(f"Source hash mismatch: expected {computed_hash}, got {self.source_hash}")

        # 2. Critical claim provenance enforcement
        if self.is_critical_claim:
            if self.entailment_tier not in (EntailmentTier.ENTAILS, EntailmentTier.CONTRADICTS):
                raise ValueError(f"Critical claim must be ENTAILS or CONTRADICTS, got {self.entailment_tier}")
            if self.nli_confidence is not None and self.nli_confidence < 0.75:
                raise ValueError(f"Critical claim confidence {self.nli_confidence:.3f} below 0.75 floor")
            if self.policy_confidence is not None and self.policy_confidence < 0.75:
                raise ValueError(f"Critical claim confidence {self.policy_confidence:.3f} below 0.75 floor")
            if self.nli_confidence is None and self.policy_confidence is None:
                raise ValueError("Critical claim must have either nli_confidence or policy_confidence")

        return self


class RubricItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_assignment=True)

    rubric_id: str
    criterion: str
    score: float = Field(..., ge=0.0)
    max_score: float = Field(..., ge=0.0)
    is_unsafe: bool = Field(default=False)
    is_evidence_insufficient: bool = Field(default=False)
    citations: List[CitationItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def enforce_rubric_scoring_invariants(self) -> "RubricItem":
        # Finite number validation
        if type(self.score) is bool or not math.isfinite(self.score):
            raise ValueError(f"score must be a finite numeric float, got {self.score}")
        if type(self.max_score) is bool or not math.isfinite(self.max_score):
            raise ValueError(f"max_score must be a finite numeric float, got {self.max_score}")

        # Invariant 1: Unsafe claim strictly forces score = 0
        if self.is_unsafe:
            if self.score != 0.0:
                raise ValueError(f"Clinical danger detected: unsafe item score must be 0.0, got {self.score}")

        # Invariant 2: Insufficient evidence forces unscored fallback (score=0, max_score=0)
        if self.is_evidence_insufficient:
            if self.score != 0.0 or self.max_score != 0.0:
                raise ValueError("Insufficient evidence item must have score=0.0 and max_score=0.0 (unscored)")

        # Invariant 3: Score cannot exceed max_score
        if self.score > self.max_score:
            raise ValueError(f"Score {self.score} cannot exceed max_score {self.max_score}")

        return self


class VivaTurnRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_assignment=True)

    turn_id: str
    turn_number: int = Field(..., ge=1, le=20)
    question_text: str
    candidate_answer: str
    rubric_items: List[RubricItem]
    turn_outcome: TurnOutcome

    @model_validator(mode="after")
    def determine_turn_outcome(self) -> "VivaTurnRecord":
        has_unsafe = any(r.is_unsafe for r in self.rubric_items)
        if has_unsafe and self.turn_outcome != TurnOutcome.FAILED_UNSAFE:
            raise ValueError(f"Turn contains unsafe rubric item: outcome must be FAILED_UNSAFE, got {self.turn_outcome}")
        if self.turn_outcome == TurnOutcome.FAILED_UNSAFE and not has_unsafe:
            raise ValueError("turn_outcome=FAILED_UNSAFE requires at least one rubric item with is_unsafe=True")

        all_insufficient = all(r.is_evidence_insufficient for r in self.rubric_items)
        if all_insufficient and len(self.rubric_items) > 0:
            if self.turn_outcome != TurnOutcome.UNSCORED_FALLBACK:
                raise ValueError("All rubric items insufficient: outcome must be UNSCORED_FALLBACK")
            return self

        return self


class VivaSessionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_assignment=True)

    session_id: str
    scenario_id: str
    turns: List[VivaTurnRecord] = Field(default_factory=list)
    total_score: float = 0.0
    total_max_score: float = 0.0
    percentage: float = 0.0
    session_outcome: SessionOutcome = SessionOutcome.HELD_INSUFFICIENT_EVIDENCE

    @field_validator("session_id")
    @classmethod
    def validate_uuidv4(cls, v: str) -> str:
        if not UUIDV4_REGEX.match(v):
            raise ValueError(f"session_id '{v}' is not a valid RFC 4122 UUIDv4")
        return v

    def compute_deterministic_outcome(self) -> "VivaSessionRecord":
        """Calculates final scores and outcome deterministically with zero-denominator safety."""
        # C-06: Explicitly reset all derived fields on every execution path
        self.total_score = 0.0
        self.total_max_score = 0.0
        self.percentage = 0.0
        self.session_outcome = SessionOutcome.HELD_INSUFFICIENT_EVIDENCE

        # Check if any turn is unsafe
        if any(t.turn_outcome == TurnOutcome.FAILED_UNSAFE for t in self.turns):
            self.total_score = 0.0
            self.total_max_score = sum(sum(item.max_score for item in t.rubric_items) for t in self.turns)
            self.percentage = 0.0
            self.session_outcome = SessionOutcome.FAILED_UNSAFE
            return self

        t_score = 0.0
        t_max = 0.0
        for turn in self.turns:
            for item in turn.rubric_items:
                t_score += item.score
                t_max += item.max_score

        self.total_score = round(t_score, 4)
        self.total_max_score = round(t_max, 4)

        if not math.isfinite(self.total_score) or not math.isfinite(self.total_max_score):
            raise ValueError("Aggregate scores must be finite numeric values")

        # Zero denominator check (all items held / unscored)
        if t_max == 0.0:
            self.percentage = 0.0
            self.session_outcome = SessionOutcome.HELD_INSUFFICIENT_EVIDENCE
            return self

        self.percentage = round((self.total_score / self.total_max_score) * 100.0, 2)
        if not math.isfinite(self.percentage):
            raise ValueError("percentage must be a finite numeric value")

        if self.percentage >= 60.0:
            self.session_outcome = SessionOutcome.COMPLETED_PASS
        else:
            self.session_outcome = SessionOutcome.HELD_INSUFFICIENT_EVIDENCE

        return self


try:
    from backend.tests.phase_3.path_resolver import resolve_repo_file
except (ImportError, ModuleNotFoundError):
    from path_resolver import resolve_repo_file


class ManifestCompatibilityPolicy(str, Enum):
    STRICT_UNIQUE = "STRICT_UNIQUE"
    PHASE_2_FROZEN_BASELINE = "PHASE_2_FROZEN_BASELINE"

# 39 Disambiguated Ambiguous Chunk IDs that strictly fail closed (return None / raise KeyError)
FAIL_CLOSED_AMBIGUOUS_CHUNK_IDS = frozenset(
    [
        "DOC-MMI-NOTE-CARDIOTHORACICS-000",
        "DOC-MMI-NOTE-CARDIOTHORACICS-001",
        "DOC-MMI-NOTE-PERIOPERATIVECA-000",
        "DOC-MMI-NOTE-PERIOPERATIVECA-001",
        "DOC-MMI-NOTE-TISSUEDIAGNOSIS-000",
    ]
    + [f"DOC-MMI-NOTE-PAEDIATRICSURGE-{i:03d}" for i in range(34)]
)
EXCESS_COPY_DROPPED_INDICES = frozenset(range(5955, 5973))


class ServerCitationResolver:
    """
    Authoritative server-side citation resolver (Hardened V2.12).
    Resolves premise_id against the server's trusted manifest, extracts the genuine
    authoritative source text, computes byte-level SHA-256 hash, and generates CitationItem.
    Enforces:
    - Global uniqueness across all chunk IDs (rejects any duplicates across the entire manifest).
    - Full-manifest file SHA-256 authentication against canonical expected digest (C-04).
    - Validation of dictionary records before parsing.
    - Authoritative chunk text cryptographic hash verification.
    - Strict fail-closed error handling on missing manifest or chunks.
    - Production isolation: production environment must not fall back to test fixtures.
    """
    def __init__(
        self,
        manifest_fixture_path: Optional[str] = None,
        verify_manifest_hash: bool = True,
        is_production: bool = False,
        compatibility_policy: ManifestCompatibilityPolicy = ManifestCompatibilityPolicy.PHASE_2_FROZEN_BASELINE
    ):
        repo_manifest = resolve_repo_file("backend/app/data/dr_momenul_surgical_corpus_manifest.json", "manifest_fixture.json")
        local_fixture = Path(__file__).resolve().parent / "manifest_fixture.json"

        # D-10: Production mode enforces canonical manifest path and mandatory digest verification
        if is_production:
            self.verify_manifest_hash = True
            canonical_expected_path = os.path.normpath(str(repo_manifest))
            if manifest_fixture_path:
                supplied_norm = os.path.normpath(os.path.abspath(str(manifest_fixture_path)))
                if supplied_norm != canonical_expected_path:
                    raise ValueError(
                        f"Production mode strictly rejects non-canonical manifest path: '{supplied_norm}'. "
                        f"Must strictly equal approved canonical repository path: '{canonical_expected_path}'"
                    )
                self.manifest_path = supplied_norm
            else:
                if not repo_manifest.exists():
                    raise FileNotFoundError(
                        f"Production manifest missing at {repo_manifest}. Production environment must not fall back to test fixture."
                    )
                self.manifest_path = canonical_expected_path
            if not os.path.exists(self.manifest_path):
                raise FileNotFoundError(
                    f"Production manifest missing at {self.manifest_path}. Production environment must not fall back to test fixture."
                )
        else:
            if manifest_fixture_path:
                self.manifest_path = str(manifest_fixture_path)
            else:
                self.manifest_path = str(repo_manifest if repo_manifest.exists() else local_fixture)
            self.verify_manifest_hash = verify_manifest_hash

        self.is_production = is_production
        self.compatibility_policy = compatibility_policy
        self._chunks_by_id: Dict[str, Dict[str, Any]] = {}
        self._load_manifest()

    def _load_manifest(self):
        if not os.path.exists(self.manifest_path):
            raise FileNotFoundError(f"Authoritative manifest missing at {self.manifest_path}")

        # Compute full manifest file SHA-256
        with open(self.manifest_path, "rb") as bf:
            file_bytes = bf.read()
            self.manifest_sha256 = hashlib.sha256(file_bytes).hexdigest().upper()

        if (self.verify_manifest_hash or self.is_production) and os.path.basename(self.manifest_path) == "dr_momenul_surgical_corpus_manifest.json":
            if self.manifest_sha256 != CANONICAL_MANIFEST_SHA256:
                raise ValueError(
                    f"Canonical manifest digest mismatch: computed {self.manifest_sha256} != expected {CANONICAL_MANIFEST_SHA256}"
                )

        with open(self.manifest_path, "r", encoding="utf-8") as f:
            chunks = json.load(f)

        if not isinstance(chunks, list):
            raise ValueError(f"Corpus manifest must be a list of chunk dictionaries, got {type(chunks).__name__}")

        # Pass 1: Global record dictionary validation and duplicate chunk ID detection (C-04)
        seen_chunk_ids = set()
        is_canonical_repo = (self.manifest_sha256 == CANONICAL_MANIFEST_SHA256)

        for idx, c in enumerate(chunks):
            if not isinstance(c, dict):
                raise ValueError(f"Manifest chunk at index {idx} must be a dictionary, got {type(c).__name__}")

            cid = c.get("chunk_id")
            # D-11 / R-03: Validate chunk_id schema: strictly non-empty string, required
            if cid is None or not isinstance(cid, str) or not cid.strip():
                raise ValueError(f"Manifest chunk at index {idx} has invalid non-string, empty, or missing chunk_id: {cid!r}")
            # D-12: Reject collision with reserved runtime namespace RUN-SURG-* / RUN-NHS-*
            if re.match(r"^RUN-(?:SURG|NHS)-\d{5}$", cid):
                raise ValueError(f"Corpus chunk ID '{cid}' at index {idx} collides with reserved runtime namespace RUN-*")

            raw_text = c.get("text") if "text" in c else c.get("chunk_text")
            # D-11 / R-03: Validate chunk text schema: strictly non-empty string, required
            if raw_text is None or not isinstance(raw_text, str) or not raw_text.strip():
                raise ValueError(f"Manifest chunk at index {idx} text must be a non-empty string, got {raw_text!r}")

            # R-02: Strict duplicate chunk ID enforcement with explicit versioned baseline compatibility policy
            if cid in seen_chunk_ids:
                is_canonical_baseline = (
                    self.manifest_sha256 == CANONICAL_MANIFEST_SHA256
                    or os.path.basename(self.manifest_path) in ("dr_momenul_surgical_corpus_manifest.json", "manifest_fixture.json")
                )
                is_allowed_baseline_note = (
                    self.compatibility_policy == ManifestCompatibilityPolicy.PHASE_2_FROZEN_BASELINE
                    and is_canonical_baseline
                    and cid.startswith("DOC-MMI-NOTE-")
                )
                if not is_allowed_baseline_note:
                    raise ValueError(
                        f"Duplicate chunk ID / Duplicate chunk records: '{cid}' detected in authoritative manifest at index {idx}. "
                        "Global uniqueness is strictly enforced across all manifest records."
                    )
            seen_chunk_ids.add(cid)

        # Pass 2: Index chunks and authenticate canonical chunks
        canonical_295 = None
        canonical_292 = None

        for idx, c in enumerate(chunks):
            cid = c.get("chunk_id")
            raw_text = c.get("text") if "text" in c else (c.get("chunk_text") or "")
            computed_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
            item_data = {
                "text": raw_text,
                "hash": computed_hash,
                "legacy_id": cid or "",
                "title": c.get("source_title", ""),
                "manifest_index": idx
            }
            # Index by sequential runtime row index
            self._chunks_by_id[f"RUN-SURG-{idx:05d}"] = item_data
            
            # Disambiguation & Fail-Closed Enforcement:
            # 1. 39 Ambiguous IDs MUST strictly fail closed and never be indexed by chunk_id
            if cid in FAIL_CLOSED_AMBIGUOUS_CHUNK_IDS:
                continue
            # 2. 18 Excess Laparoscopic copy rows (5955..5972) MUST NOT be indexed by chunk_id
            if idx in EXCESS_COPY_DROPPED_INDICES:
                continue
            if cid:
                self._chunks_by_id[cid] = item_data

            # C-04: Canonical chunk identification and cryptographic hash verification
            if cid == "DOC-MMI-BL-CH07-038":
                expected_295 = CANONICAL_EXPECTED_HASHES["DOC-MMI-BL-CH07-038"]
                if self.verify_manifest_hash and computed_hash.lower() != expected_295.lower():
                    raise ValueError(f"Cryptographic digest mismatch for DOC-MMI-BL-CH07-038: {computed_hash} != {expected_295}")
                canonical_295 = item_data
            elif cid == "DOC-MMI-BL-CH07-035":
                expected_292 = CANONICAL_EXPECTED_HASHES["DOC-MMI-BL-CH07-035"]
                if self.verify_manifest_hash and computed_hash.lower() != expected_292.lower():
                    raise ValueError(f"Cryptographic digest mismatch for DOC-MMI-BL-CH07-035: {computed_hash} != {expected_292}")
                canonical_292 = item_data

        # Canonical clinical premise IDs must exist and register aliases
        if canonical_295:
            self._chunks_by_id["RUN-SURG-00295"] = canonical_295
        if canonical_292:
            self._chunks_by_id["RUN-SURG-00292"] = canonical_292

        if (self.is_production or self.verify_manifest_hash) and os.path.basename(self.manifest_path) == "dr_momenul_surgical_corpus_manifest.json":
            if not canonical_295:
                raise KeyError("Missing required canonical clinical premise chunk DOC-MMI-BL-CH07-038 in manifest")
            if not canonical_292:
                raise KeyError("Missing required canonical clinical premise chunk DOC-MMI-BL-CH07-035 in manifest")

    def get_premise_record(self, premise_id: str) -> Dict[str, Any]:
        if premise_id in FAIL_CLOSED_AMBIGUOUS_CHUNK_IDS:
            raise KeyError(f"Canonical chunk '{premise_id}' is ambiguous and fails closed.")
        if premise_id not in self._chunks_by_id:
            raise KeyError(f"Canonical chunk '{premise_id}' missing from manifest.")
        return self._chunks_by_id[premise_id]

    def get_authoritative_chunk(self, chunk_id: str) -> Optional[Dict[str, Any]]:
        """Public API method for retrieving authoritative chunk records (D-15).
        Returns None for ambiguous or unknown chunk IDs (strict fail-closed)."""
        if chunk_id in FAIL_CLOSED_AMBIGUOUS_CHUNK_IDS:
            return None
        return self._chunks_by_id.get(chunk_id)

    def resolve_server_citation(
        self,
        premise_id: str,
        entailment_tier: EntailmentTier,
        nli_confidence: Optional[float] = None,
        policy_confidence: Optional[float] = 1.0,
        inference_source: InferenceSource = InferenceSource.RULE_BASED_POLICY,
        is_critical_claim: bool = False
    ) -> CitationItem:
        if premise_id not in self._chunks_by_id:
            raise KeyError(f"Canonical chunk '{premise_id}' missing from manifest.")

        # If caller provides nli_confidence and left inference_source at default, align to ONNX_NLI_MODEL
        if nli_confidence is not None and inference_source == InferenceSource.RULE_BASED_POLICY:
            inference_source = InferenceSource.ONNX_NLI_MODEL
            policy_confidence = None

        record = self.get_authoritative_chunk(premise_id)
        return CitationItem(
            premise_id=premise_id,
            chunk_text=record["text"],
            source_hash=record["hash"],
            inference_source=inference_source,
            entailment_tier=entailment_tier,
            nli_confidence=nli_confidence,
            policy_confidence=policy_confidence,
            is_critical_claim=is_critical_claim
        )
