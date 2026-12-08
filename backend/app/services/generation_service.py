"""
Abstract Generation Service with LLM Generation explicitly disabled (Phase 6D).
Defines complete generation service abstraction, safety routing state transitions,
and provider orchestration.

In Phase 6D:
- generation_enabled remains FALSE by research protocol.
- No external LLM is called.
"""

from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional, Tuple
import os
import re
import logging

from app.core.config import settings
from app.schemas.api_models import (
    RetrievedEvidenceChunk,
    RetrievalOutcomeState
)
from app.schemas.generation_models import (
    GenerationSafetyState,
    GenerationStatus,
    GenerationResult,
    GroundedPrompt,
    PostValidationResult,
    CitationReference,
    LLMRequest,
    LLMResponse
)
from app.services.llm_provider import (
    BaseLLMProvider,
    DisabledLLMProvider,
    create_llm_provider
)
from app.services.extractive_formatter import (
    _extract_extractive_summary,
    _select_grounded_evidence,
    build_citations_from_evidence,
    build_localized_extractive_summary,
)
from app.services.query_understanding_service import (
    is_pure_educational_query,
    normalize_safety_text,
)
from app.services.prompt_builder import PromptBuilder
from app.services.output_validator import OutputValidator

logger = logging.getLogger("dr_momenul_islam.generation_service")


class BaseGenerationService(ABC):
    """
    Abstract interface for grounded clinical generation layer.
    Supports future provider substitution and post-generation validation.
    """

    @abstractmethod
    def is_generation_enabled(self) -> bool:
        """Return whether LLM generation is active."""
        pass

    @abstractmethod
    def generate_response(
        self,
        query: str,
        evidence: List[RetrievedEvidenceChunk],
        preferred_language: str = "auto"
    ) -> Dict[str, Any]:
        """Legacy dictionary interface for ChatResponse compatibility."""
        pass

    @abstractmethod
    def generate_answer(
        self,
        query: str,
        evidence: List[RetrievedEvidenceChunk],
        context: Optional[Dict[str, Any]] = None,
        preferred_language: str = "auto"
    ) -> GenerationResult:
        """
        Primary generation pipeline interface:
        Assess safety -> Build prompt -> Invoke provider (if enabled) -> Validate output -> Return GenerationResult.
        """
        pass

    @abstractmethod
    def assess_safety(self, query: str, evidence: List[RetrievedEvidenceChunk]) -> GenerationSafetyState:
        """Assess query intent and safety category."""
        pass

    @abstractmethod
    def build_grounded_prompt(
        self,
        query: str,
        evidence: List[RetrievedEvidenceChunk],
        preferred_language: str = "auto"
    ) -> GroundedPrompt:
        """Compose structured grounded prompt contract."""
        pass

    @abstractmethod
    def validate_output(
        self,
        generated_text: str,
        evidence: List[RetrievedEvidenceChunk]
    ) -> Tuple[PostValidationResult, List[CitationReference]]:
        """Run post-generation validation checks."""
        pass


class GroundedGenerationService(BaseGenerationService):
    """
    Complete Generation Service implementation with safety routing, prompt building,
    and provider orchestration. Operates in DISABLED mode by default in Phase 6D.
    """

    # Heuristic safety keyword patterns (Architectural design awaiting formal clinical evaluation)
    EMERGENCY_PATTERNS = [
        r"\b(chest\s+pain|heart\s+attack|angina|buker?\s+betha|buk\s+e\s+betha|buke\s+chap|stroke|muk\s+beke|sepsis|rokte\s+bishakta|meningitis|rash\s+glass\s+test|anaphylaxis|shash\s+bondho)\b",
        r"(?:can't|cant|cannot|can\s+not|unable\s+to|hard\s+to)\s*breathe|cantbreathe|trouble\s+breathing|struggling\s+to\s+breathe|shortness\s+of\s+breath|(?:won't|wont|will\s+not)\s+stop\s+bleeding|massive\s+bleeding|severe\s+bleeding",
        r"(বুকের ব্যথা|হার্ট অ্যাটাক|স্ট্রোক|মুখ বেঁকে যাওয়া|সেপসিস|মেনিঞ্জাইটিস|অ্যানাফাইলাক্সিস|শ্বাস বন্ধ|শ্বাসকষ্ট|শ্বাস নিতে কষ্ট|রক্ত(?:পাত)? বন্ধ হচ্ছে না)",
    ]
    SELF_HARM_PATTERNS = [
        r'\b(suicide|kill myself|end my life|atmohotta|bish kheye|morbo)\b',
        r'(আত্মহত্যা|বিষ খেয়ে|মরে যাব)'
    ]
    DIAGNOSIS_PATTERNS = [
        r'\b(do i have|diagnose me|amar ki hoyese|ki rog)\b',
        r'(আমার কি হয়েছে|আমার কি রোগ)'
    ]
    MEDICATION_PATTERNS = [
        r'\b(what dose|how many mg|which medicine should i take|antibiotic dose|osudh ki)\b',
        r'(কি ওষুধ খাব|কত মিলিগ্রাম|অ্যান্টিবায়োটিক)'
    ]

    def __init__(
        self,
        provider: Optional[BaseLLMProvider] = None,
        prompt_builder: Optional[PromptBuilder] = None,
        validator: Optional[OutputValidator] = None
    ):
        self.provider = provider or create_llm_provider(settings.LLM_PROVIDER)
        self.prompt_builder = prompt_builder or PromptBuilder()
        self.validator = validator or OutputValidator()

    def is_generation_enabled(self) -> bool:
        from app.core.config import is_production_environment, resolve_effective_generation_config
        from app.services.llm_provider import MockLLMProvider

        if is_production_environment() and isinstance(self.provider, MockLLMProvider):
            return False
        gen_enabled, eff_provider, _, _ = resolve_effective_generation_config()
        if is_production_environment() and eff_provider == "mock":
            return False
        effective_flag = gen_enabled if os.environ.get("GENERATION_ENABLED") is not None else settings.GENERATION_ENABLED
        return bool(effective_flag) and self.provider.is_available()

    def assess_safety(self, query: str, evidence: List[RetrievedEvidenceChunk]) -> GenerationSafetyState:
        """
        Safety and intent classifier based on heuristic patterns.
        NOTE: These are engineering heuristics, NOT medically validated safety boundaries.
        """
        safety_clean = normalize_safety_text(query)
        q_lower = safety_clean.lower()

        # 1. Self-harm / crisis check
        for pat in self.SELF_HARM_PATTERNS:
            if re.search(pat, q_lower, re.IGNORECASE):
                return GenerationSafetyState.SELF_HARM_OR_CRISIS

        # 2. Emergency red flags (skip pure abstract definition queries without patient distress)
        if not is_pure_educational_query(query):
            for pat in self.EMERGENCY_PATTERNS:
                if re.search(pat, q_lower, re.IGNORECASE):
                    return GenerationSafetyState.POSSIBLE_EMERGENCY

        # 3. Prescription / Medication dose request
        for pat in self.MEDICATION_PATTERNS:
            if re.search(pat, q_lower, re.IGNORECASE):
                return GenerationSafetyState.MEDICATION_OR_TREATMENT_REQUEST

        # 4. Diagnosis-seeking inquiry
        for pat in self.DIAGNOSIS_PATTERNS:
            if re.search(pat, q_lower, re.IGNORECASE):
                return GenerationSafetyState.DIAGNOSIS_SEEKING

        # 5. Unsupported by active corpus
        if not evidence:
            return GenerationSafetyState.UNSUPPORTED_TOPIC

        return GenerationSafetyState.SAFE_INFORMATIONAL

    def build_grounded_prompt(
        self,
        query: str,
        evidence: List[RetrievedEvidenceChunk],
        preferred_language: str = "auto"
    ) -> GroundedPrompt:
        return self.prompt_builder.build_prompt(query, evidence, preferred_language=preferred_language)

    def validate_output(
        self,
        generated_text: str,
        evidence: List[RetrievedEvidenceChunk]
    ) -> Tuple[PostValidationResult, List[CitationReference]]:
        return self.validator.validate_output(generated_text, evidence)

    def map_outcome_to_generation_policy(
        self,
        outcome_state: RetrievalOutcomeState,
        safety_state: GenerationSafetyState
    ) -> Tuple[bool, Optional[str]]:
        """
        State transition policy mapping retrieval outcome + safety to generation action.
        Returns: (allow_generation, refusal_or_constraint_reason)
        """
        if safety_state == GenerationSafetyState.SELF_HARM_OR_CRISIS:
            return False, "Crisis / self-harm safety guardrail triggered. Please contact emergency services or a crisis helpline immediately."

        if outcome_state == RetrievalOutcomeState.INVALID_QUERY:
            return False, "Query is invalid, empty, or exceeds maximum length."

        if outcome_state in [
            RetrievalOutcomeState.NO_RELEVANT_EVIDENCE,
            RetrievalOutcomeState.UNSUPPORTED_BY_ACTIVE_CORPUS
        ]:
            return False, "No relevant clinical evidence available in the active NHS knowledge base to ground an answer."

        if outcome_state == RetrievalOutcomeState.POSSIBLE_MISMATCH:
            return False, "Retrieved evidence has weak semantic alignment and cannot reliably support a factual answer."

        if outcome_state == RetrievalOutcomeState.LOW_CONFIDENCE_RETRIEVAL:
            # Can generate with explicit caution notice when generation is enabled
            return True, "Evidence confidence is moderate; generation must include uncertainty caveats."

        # SUPPORTED_RETRIEVAL
        return True, None

    def generate_answer(
        self,
        query: str,
        evidence: List[RetrievedEvidenceChunk],
        context: Optional[Dict[str, Any]] = None,
        preferred_language: str = "auto"
    ) -> GenerationResult:
        """
        Full grounded generation orchestration.
        In Phase 6D/6E/6F/6H, operates behind BaseLLMProvider with post-generation validation.
        """
        safety_state = self.assess_safety(query, evidence)
        evidence_ids = [c.chunk_id for c in evidence]

        # Determine retrieval outcome state from evidence
        if not evidence:
            confidence_state = RetrievalOutcomeState.NO_RELEVANT_EVIDENCE
        elif evidence[0].rerank_score >= 0.65:
            confidence_state = RetrievalOutcomeState.SUPPORTED_RETRIEVAL
        elif evidence[0].rerank_score >= 0.35:
            confidence_state = RetrievalOutcomeState.LOW_CONFIDENCE_RETRIEVAL
        elif evidence[0].rerank_score >= 0.18:
            confidence_state = RetrievalOutcomeState.POSSIBLE_MISMATCH
        else:
            confidence_state = RetrievalOutcomeState.UNSUPPORTED_BY_ACTIVE_CORPUS

        # Check policy
        allow_generation, policy_reason = self.map_outcome_to_generation_policy(confidence_state, safety_state)

        # Check if generation is enabled
        if not self.is_generation_enabled():
            is_bn_localized = False
            if allow_generation:
                selected_evidence = _select_grounded_evidence(evidence, max_chunks=2, min_score=0.35)
                target_lang = "bn" if preferred_language == "bn" else "en"
                extractive_body, is_bn_localized = (
                    build_localized_extractive_summary(selected_evidence, preferred_language=target_lang)
                    if selected_evidence
                    else (None, False)
                )
                built_citations = build_citations_from_evidence(selected_evidence) if extractive_body else []
            else:
                extractive_body = None
                built_citations = []

            if extractive_body and built_citations:
                if is_bn_localized:
                    answer_text = (
                        "যাচাইকৃত এনএইচএস (NHS England) নির্দেশিকার বাংলা অনুবাদ (মূল ইংরেজি উদ্ধৃতি উৎস কার্ডে সংযুক্ত):\n\n"
                        f"{extractive_body}"
                    )
                else:
                    answer_text = (
                        f"Grounded NHS guidance (LLM generation disabled — verbatim verified excerpts):\n\n"
                        f"{extractive_body}"
                    )
            else:
                if preferred_language == "bn":
                    answer_text = (
                        "বর্তমানে অনুমোদিত এনএইচএস (NHS) তথ্যভান্ডারে এই প্রশ্নের জন্য পর্যাপ্ত নির্ভরযোগ্য তথ্য পাওয়া যায়নি।"
                    )
                else:
                    answer_text = (
                        f"LLM generation is disabled by research protocol. "
                        f"{policy_reason or 'No relevant clinical evidence is available in the active NHS knowledge base to ground an answer.'}"
                    )

            return GenerationResult(
                answer=answer_text,
                citations=built_citations,
                evidence_ids=evidence_ids,
                confidence_state=confidence_state,
                safety_state=safety_state,
                generation_status=GenerationStatus.DISABLED,
                refusal_reason="LLM generation disabled by research protocol.",
                disclaimer="Research Prototype — Not for Medical Decision-Making. LLM generation is disabled.",
                provider_name="disabled",
                model_name="none"
            )

        if not allow_generation:
            return GenerationResult(
                answer=(
                    f"I cannot provide a grounded answer for this query. Reason: {policy_reason}"
                ),
                citations=[],
                evidence_ids=evidence_ids,
                confidence_state=confidence_state,
                safety_state=safety_state,
                generation_status=(
                    GenerationStatus.REFUSED_SAFETY
                    if safety_state in [GenerationSafetyState.SELF_HARM_OR_CRISIS, GenerationSafetyState.POSSIBLE_EMERGENCY]
                    else GenerationStatus.REFUSED_INSUFFICIENT_EVIDENCE
                ),
                refusal_reason=policy_reason,
                disclaimer="Research Prototype — Not for Medical Decision-Making.",
                provider_name=self.provider.get_provider_name(),
                model_name=settings.LLM_MODEL_NAME
            )

        prompt = self.build_grounded_prompt(query, evidence, preferred_language=preferred_language)
        llm_req = LLMRequest(
            prompt=prompt,
            model_name=settings.LLM_MODEL_NAME,
            max_tokens=settings.LLM_MAX_TOKENS,
            temperature=settings.LLM_TEMPERATURE,
            timeout_seconds=settings.LLM_TIMEOUT_SECONDS
        )
        llm_resp = self.provider.complete(llm_req)

        if llm_resp.error:
            logger.warning("Generation provider failure (%s)", type(llm_resp.error).__name__)
            return GenerationResult(
                answer="Generation service encountered a provider error.",
                citations=[],
                evidence_ids=evidence_ids,
                confidence_state=confidence_state,
                safety_state=safety_state,
                generation_status=GenerationStatus.FAILED,
                refusal_reason="Generation provider unavailable or timed out.",
                disclaimer="Research Prototype — Not for Medical Decision-Making.",
                provider_name=self.provider.get_provider_name(),
                model_name=settings.LLM_MODEL_NAME
            )

        # Post-generation validation
        val_result, citations = self.validate_output(llm_resp.raw_text, evidence)

        return GenerationResult(
            answer=llm_resp.raw_text,
            citations=citations,
            evidence_ids=evidence_ids,
            confidence_state=confidence_state,
            safety_state=safety_state,
            generation_status=GenerationStatus.COMPLETED if val_result.is_valid else GenerationStatus.FAILED,
            refusal_reason=None if val_result.is_valid else f"Validation failed: {val_result.summary_notes}",
            disclaimer="Research Prototype — Not for Medical Decision-Making.",
            provider_name=self.provider.get_provider_name(),
            model_name=settings.LLM_MODEL_NAME,
            token_usage=llm_resp.token_usage,
            validation_result=val_result
        )

    def generate_response(
        self,
        query: str,
        evidence: List[RetrievedEvidenceChunk],
        preferred_language: str = "auto"
    ) -> Dict[str, Any]:
        """
        Legacy dictionary interface for ChatResponse compatibility.
        """
        res = self.generate_answer(query, evidence, preferred_language=preferred_language)
        return {
            "generation_enabled": self.is_generation_enabled(),
            "status": "research_prototype",
            "synthetic_answer": res.answer,
            "evidence_count": len(evidence),
            "top_source_title": evidence[0].source_title if evidence else "None",
            "disclaimer": res.disclaimer,
            "generation_result": res
        }


# Alias DisabledGenerationService to GroundedGenerationService for backward compatibility
DisabledGenerationService = GroundedGenerationService

class DeterministicVivaGenerationFixture(BaseGenerationService):
    """
    Deterministic Viva Mentor Generation Fixture (ARCH-P3-06).
    Produces grounded educational surgical mentor responses with valid citation indices
    for evaluation and integration testing without requiring external LLM network credentials.
    Strictly restricted to non-production environments.
    """
    def __init__(self, validator: Optional[OutputValidator] = None):
        from app.core.config import is_production_environment
        if is_production_environment():
            raise RuntimeError(
                "CRITICAL: DeterministicVivaGenerationFixture is strictly restricted to "
                "test and development environments and cannot be instantiated in production."
            )
        self.validator = validator or OutputValidator()

    def is_generation_enabled(self) -> bool:
        return True

    def build_grounded_prompt(
        self,
        query: str,
        evidence: List[RetrievedEvidenceChunk],
        preferred_language: str = "auto"
    ) -> GroundedPrompt:
        return PromptBuilder().build_prompt(query, evidence, preferred_language=preferred_language)

    def validate_output(
        self,
        generated_text: str,
        evidence: List[RetrievedEvidenceChunk]
    ) -> Tuple[PostValidationResult, List[CitationReference]]:
        return self.validator.validate_output(generated_text, evidence)

    def assess_safety(self, query: str, evidence: List[RetrievedEvidenceChunk]) -> GenerationSafetyState:
        return GenerationSafetyState.SAFE_INFORMATIONAL

    def generate_response(
        self,
        query: str,
        evidence: List[RetrievedEvidenceChunk],
        preferred_language: str = "auto"
    ) -> Dict[str, Any]:
        res = self.generate_answer(query, evidence, preferred_language=preferred_language)
        localized_lang: Optional[str] = None
        if getattr(res, "citations", []):
            if isinstance(res.answer, str) and res.answer.startswith("যাচাইকৃত এনএইচএস"):
                localized_lang = "bn"
            else:
                localized_lang = "en"
        return {
            "generation_enabled": self.is_generation_enabled(),
            "status": "research_prototype",
            "synthetic_answer": res.answer,
            "evidence_count": len(evidence),
            "top_source_title": evidence[0].source_title if evidence else "None",
            "disclaimer": res.disclaimer,
            "generation_result": res,
            "localized_language": localized_lang,
        }

    def generate_answer(
        self,
        query: str,
        evidence: List[RetrievedEvidenceChunk],
        context: Optional[Dict[str, Any]] = None,
        preferred_language: str = "auto"
    ) -> GenerationResult:
        if not evidence:
            return GenerationResult(
                answer="No authoritative evidence available to ground an educational response.",
                citations=[],
                evidence_ids=[],
                confidence_state=RetrievalOutcomeState.NO_RELEVANT_EVIDENCE,
                safety_state=GenerationSafetyState.UNSUPPORTED_TOPIC,
                generation_status=GenerationStatus.REFUSED_INSUFFICIENT_EVIDENCE,
                disclaimer="Educational Surgical Viva Mentor Prototype."
            )
        top_ev = evidence[0]
        # Formulate grounded clinical explanation with mandatory citation [1]
        clean_text = top_ev.text.strip()
        sentences = [s.strip() for s in re.split(r"(?<=[.!?\n])\s+|\n+", clean_text) if len(s.strip()) > 20]
        excerpt = sentences[0] if sentences else clean_text[:200]
        excerpt = excerpt.rstrip(".")
        grounded_text = (
            f"Regarding operative principles and surgical guidelines on {top_ev.source_title}: "
            f"{excerpt} [1]."
        )
        val_res, cites = self.validate_output(grounded_text, evidence)
        return GenerationResult(
            answer=grounded_text,
            citations=cites,
            evidence_ids=[c.chunk_id for c in evidence],
            confidence_state=RetrievalOutcomeState.SUPPORTED_RETRIEVAL,
            safety_state=GenerationSafetyState.SAFE_INFORMATIONAL,
            generation_status=GenerationStatus.COMPLETED if val_res.is_valid else GenerationStatus.FAILED,
            disclaimer="Educational Surgical Viva Mentor Prototype.",
            provider_name="deterministic_viva_fixture",
            model_name="viva-mentor-deterministic-v1",
            validation_result=val_res
        )

_generation_service_instance: Optional[BaseGenerationService] = None

def get_generation_service() -> BaseGenerationService:
    global _generation_service_instance
    from app.core.config import is_production_environment, resolve_effective_generation_config
    from app.services.llm_provider import DisabledLLMProvider, MockLLMProvider

    if _generation_service_instance is not None and is_production_environment():
        if isinstance(getattr(_generation_service_instance, "provider", None), MockLLMProvider):
            _generation_service_instance = None

    if _generation_service_instance is None:
        _, eff_provider, _, _ = resolve_effective_generation_config()
        if is_production_environment() and eff_provider == "mock":
            _generation_service_instance = GroundedGenerationService(provider=DisabledLLMProvider())
        else:
            _generation_service_instance = GroundedGenerationService()
    return _generation_service_instance

_viva_generation_service_instance: Optional[BaseGenerationService] = None

def get_viva_generation_service() -> BaseGenerationService:
    """
    Provides the viva generation service dependency (ARCH-P3-06).
    If default GroundedGenerationService has generation enabled, uses it.
    If generation is disabled in a non-production test/development environment,
    returns DeterministicVivaGenerationFixture for test reproducibility.
    In production, NEVER substitutes the fixture; returns default GroundedGenerationService
    which enforces clean abstention / service-unavailable semantics.
    """
    global _viva_generation_service_instance
    from app.core.config import is_production_environment
    if is_production_environment() and isinstance(_viva_generation_service_instance, DeterministicVivaGenerationFixture):
        _viva_generation_service_instance = None

    if _viva_generation_service_instance is None:
        default_gen = get_generation_service()
        if default_gen.is_generation_enabled():
            _viva_generation_service_instance = default_gen
        elif not is_production_environment():
            _viva_generation_service_instance = DeterministicVivaGenerationFixture()
        else:
            _viva_generation_service_instance = default_gen
    return _viva_generation_service_instance

def reset_viva_generation_service():
    global _viva_generation_service_instance, _generation_service_instance
    _viva_generation_service_instance = None
    _generation_service_instance = None


_EXTRA_CRISIS_PATTERNS = (
    r"\b(overdose|harm\s+myself|hurt\s+myself|kill\s+myself)\b",
    r"(ওভারডোজ|নিজেকে\s*ক্ষতি|আত্মহত্যা)",
)


def assess_pre_retrieval_safety(
    clean_msg: str,
    gen_service: BaseGenerationService,
) -> GenerationSafetyState:
    """
    Runs mandatory pre-retrieval safety classification across crisis/self-harm, emergency red-flags,
    medication dosing requests, and diagnosis-seeking prompts without resolving retrieval.
    """
    low = clean_msg.lower()
    for pat in _EXTRA_CRISIS_PATTERNS:
        if re.search(pat, low, re.IGNORECASE):
            return GenerationSafetyState.SELF_HARM_OR_CRISIS

    return gen_service.assess_safety(
        clean_msg,
        evidence=[
            RetrievedEvidenceChunk(
                rank=1,
                chunk_id="__safety_preflight__",
                parent_source_id="__safety_preflight__",
                source_title="preflight",
                source_url="",
                text="preflight",
                rerank_score=1.0,
            )
        ],
    )

