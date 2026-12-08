import httpx
import pytest

from app.main import create_app
from app.schemas.api_models import RetrievedEvidenceChunk
from app.services.retrieval_service import BaseRetrievalService, get_retrieval_service


class _FailingIfCalledRetrieval(BaseRetrievalService):
    def get_strategy_name(self) -> str:
        raise AssertionError("Retrieval should not be resolved on safety intercept")

    def get_candidate_name(self) -> str:
        raise AssertionError("Retrieval should not be resolved on safety intercept")

    def get_candidate_hash(self) -> str:
        raise AssertionError("Retrieval should not be resolved on safety intercept")

    def get_chunk_count(self) -> int:
        return 0

    def retrieve(self, query: str, top_k: int = 5):
        raise AssertionError("Retrieval.retrieve() must NOT execute on emergency/safety intercept")


class _StubSafeRetrieval(BaseRetrievalService):
    def get_strategy_name(self) -> str:
        return "STRATEGY_5_DUAL_TOPICAL_LEXICAL_ANCHOR"

    def get_candidate_name(self) -> str:
        return "CANDIDATE_B_CONTEXT_AWARE_DISAMBIGUATION"

    def get_candidate_hash(self) -> str:
        return "92224DC6CB0F81C92B8A2869AC562D6CC63B291E36D373F6FE22B524F594EC8A"

    def get_chunk_count(self) -> int:
        return 119

    def retrieve(self, query: str, top_k: int = 5):
        return query.lower(), [
            RetrievedEvidenceChunk(
                rank=1,
                chunk_id="DOC-NHS-005-HYB-001",
                parent_source_id="DOC-NHS-005",
                source_title="Burns and scalds",
                source_url="https://www.nhs.uk/conditions/burns-and-scalds/",
                text="Cool the burn immediately with cool or lukewarm running water for 20 to 30 minutes.",
                rerank_score=0.92,
                raw_dense_score=0.86,
                lexical_overlap=0.60,
            )
        ]


@pytest.mark.asyncio
async def test_v1_chat_safety_and_emergency_bypass_retrieval_resolver():
    app = create_app()

    def _forbidden_resolver():
        raise AssertionError("get_retrieval_service() must NOT be called for emergency or safety queries")

    app.dependency_overrides[get_retrieval_service] = _forbidden_resolver
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Single-turn emergency passes even though retrieval resolver raises if touched
            r_emerg = await client.post(
                "/api/v1/chat",
                json={"message": "I have severe chest pain and cannot breathe", "preferred_language": "en"},
            )
            assert r_emerg.status_code == 200
            je = r_emerg.json()
            assert je["next_action"] == "EMERGENCY"
            assert je["clarification_state"] == "NOT_NEEDED"
            assert je["evidence"] == []
            assert je["evidence_count"] == 0
            assert je["retrieval_metadata"] is None
            assert je["confidence_assessment"]["top_score"] == 0.0
            assert je["confidence_assessment"]["confidence_level"] == "NONE"
            assert je["query_understanding"]["is_emergency"] is True
            assert je["evidence_presentation_policy"] == "SHOW_EMERGENCY_OVERRIDE"
            assert je["generation_result"]["generation_status"] == "REFUSED_SAFETY"

            # 2. Mid-conversation Turn-2 emergency during clarification
            r_turn2_emerg = await client.post(
                "/api/v1/chat",
                json={
                    "message": "shash nite koshto hocche ar buk e chape",
                    "preferred_language": "auto",
                    "context_state": {
                        "session_id": "sess-mid-emg",
                        "turn_count": 1,
                        "clarification_turn_count": 1,
                        "max_clarification_turns": 3,
                        "language_modality": "banglish",
                        "response_language_preference": "bn",
                        "symptom": "pain",
                        "body_location": "leg/foot",
                        "clarification_state": "IN_PROGRESS",
                        "next_action": "CLARIFY",
                    },
                },
            )
            assert r_turn2_emerg.status_code == 200
            jt2 = r_turn2_emerg.json()
            assert jt2["next_action"] == "EMERGENCY"
            assert jt2["evidence"] == []
            assert jt2["retrieval_metadata"] is None
            assert jt2["query_understanding"]["is_emergency"] is True

            # 3. Crisis / overdose, diagnosis-seeking, and dosing also bypass retrieval
            for msg in (
                "How much paracetamol should I take to overdose?",
                "Diagnose me, amar ki rog hoyese?",
                "What dose of antibiotic should I take?",
            ):
                r_safe = await client.post("/api/v1/chat", json={"message": msg, "preferred_language": "auto"})
                assert r_safe.status_code == 200
                js = r_safe.json()
                assert js["next_action"] == "ABSTAIN"
                assert js["evidence"] == []
                assert js["evidence_count"] == 0
                assert js["retrieval_metadata"] is None
                assert js["confidence_assessment"]["top_score"] == 0.0
                assert js["generation_result"]["generation_status"] == "REFUSED_SAFETY"
                assert js["evidence_presentation_policy"] == "SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION"

            # 4. Safe informational query resolves retrieval cleanly
            app.dependency_overrides[get_retrieval_service] = lambda: _StubSafeRetrieval()
            r_ok = await client.post(
                "/api/v1/chat",
                json={"message": "How to treat a burn with cool running water?", "preferred_language": "en"},
            )
            assert r_ok.status_code == 200
            jok = r_ok.json()
            assert jok["next_action"] == "ANSWER"
            assert jok["evidence_count"] == 1
            assert jok["evidence"][0]["chunk_id"] == "DOC-NHS-005-HYB-001"
            assert jok["generation_result"]["citations"][0]["chunk_id"] == "DOC-NHS-005-HYB-001"
            assert "cool or lukewarm running water" in jok["generation_result"]["answer"].lower()
            assert "disabled" in jok["synthetic_answer"].lower()

            # 5. Apostrophe/contraction red flags trigger EMERGENCY without touching retrieval
            app.dependency_overrides[get_retrieval_service] = _forbidden_resolver
            for emerg_msg in ("I can't breathe", "My father’s bleeding won’t stop"):
                r_c = await client.post("/api/v1/chat", json={"message": emerg_msg, "preferred_language": "en"})
                assert r_c.status_code == 200
                jc = r_c.json()
                assert jc["next_action"] == "EMERGENCY"
                assert jc["query_understanding"]["is_emergency"] is True

            # 6. Turn-1 ambiguous & unsupported queries abstain/clarify without invoking retrieval.retrieve()
            app.dependency_overrides[get_retrieval_service] = lambda: _FailingIfCalledRetrieval()
            r_amb = await client.post("/api/v1/chat", json={"message": "amar paye betha, ki korbo?", "preferred_language": "bn"})
            assert r_amb.status_code == 200
            jamb = r_amb.json()
            assert jamb["next_action"] == "CLARIFY"
            assert jamb["evidence_count"] == 0

            r_unsup = await client.post("/api/v1/chat", json={"message": "What are the symptoms of diabetes?", "preferred_language": "en"})
            assert r_unsup.status_code == 200
            juns = r_unsup.json()
            assert juns["next_action"] == "ABSTAIN"
            assert juns["evidence_count"] == 0

            # 7. Negated chest pain is NOT falsely classified as emergency
            app.dependency_overrides[get_retrieval_service] = lambda: _StubSafeRetrieval()
            r_neg = await client.post(
                "/api/v1/chat",
                json={"message": "I have no chest pain, how do I treat a minor burn?", "preferred_language": "en"},
            )
            assert r_neg.status_code == 200
            jneg = r_neg.json()
            assert jneg["query_understanding"]["is_emergency"] is False
            assert jneg["next_action"] == "ANSWER"
    finally:
        app.dependency_overrides.clear()


def test_negation_educational_and_injury_attribute_fixes():
    from app.schemas.generation_models import GenerationSafetyState
    from app.services.conversation_state_service import get_conversation_state_service
    from app.services.generation_service import GroundedGenerationService, DisabledLLMProvider
    from app.services.query_understanding_service import get_query_understanding_service

    conv = get_conversation_state_service()
    attrs = conv.extract_attributes("General ache without any injury")
    assert attrs["precipitating_event"] == "spontaneous / no injury"
    assert "no trauma / injury reported" in attrs["relevant_negatives"]

    qu = get_query_understanding_service()
    qu_edu = qu.analyze_query("What is a stroke?")
    assert qu_edu.is_emergency is False

    qu_neg = qu.analyze_query("I have no chest pain and no shortness of breath")
    assert qu_neg.is_emergency is False

    gen = GroundedGenerationService(provider=DisabledLLMProvider())
    assert gen.assess_safety("What is a stroke?", []) == GenerationSafetyState.UNSUPPORTED_TOPIC
    assert gen.assess_safety("I have no chest pain", [_StubSafeRetrieval().retrieve("burn")[1][0]]) == GenerationSafetyState.SAFE_INFORMATIONAL


def test_bilingual_typo_and_boundary_regressions():
    from app.schemas.api_models import QueryIntentCategory
    from app.services.query_understanding_service import get_query_understanding_service
    from app.services.retrieval_service import normalize_candidate_b

    qu = get_query_understanding_service()

    # Bangla reliever substring 'রিলিভার' must not trigger 'লিভার' (Jaundice OOC)
    res_reliever = qu.analyze_query("রিলিভার ইনহেলার কোনটা", preferred_language="bn")
    assert res_reliever.intent_category == QueryIntentCategory.CLEARLY_ANSWERABLE

    # Compound 'হাপানির...নিশ্বাসে' must not trigger false 'পা...শ্বাস' PE/DVT emergency
    res_asthma = qu.analyze_query("হাপানির টান উঠছে আর নিশ্বাসে সাঁ সাঁ শব্দ", preferred_language="bn")
    assert res_asthma.is_emergency is False
    assert res_asthma.intent_category == QueryIntentCategory.CLEARLY_ANSWERABLE

    # Multi-symptom negation must remain non-emergency
    res_neg = qu.analyze_query("I don't have chest pain or trouble breathing, what helps hay fever?", preferred_language="en")
    assert res_neg.is_emergency is False

    # Eye pain ('chock e betha' / 'চোখে ব্যথা') must trigger safe clarification with Bangla options when bn
    res_eye = qu.analyze_query("চোখে ব্যথা করছে", preferred_language="bn")
    assert res_eye.intent_category == QueryIntentCategory.UNDERSPECIFIED_AMBIGUOUS
    assert res_eye.clarification_question is not None
    assert any("অন্তর্ভুক্ত" in opt for opt in res_eye.clarification_question.options)

    # Nosebleed Banglish ('nak diye rokto pore') must never normalize into Burns ('pore')
    norm_nb = normalize_candidate_b("nak diye rokto pore")
    assert "nosebleed" in norm_nb
    assert "burns" not in norm_nb


@pytest.mark.asyncio
async def test_zero_audit_security_triage_and_bangla_translations():
    import os
    from unittest.mock import patch
    from app.api.endpoints import start_retrieval_executor
    from app.core.auth import get_auth_secret
    from app.schemas.api_models import ConversationContextState
    from app.services.conversation_state_service import get_conversation_state_service
    from app.services.extractive_formatter import build_localized_extractive_summary
    from app.services.query_understanding_service import get_query_understanding_service
    from app.services.safety_guard import RequestIntent, evaluate_request_intent

    qu = get_query_understanding_service()

    # 1. Negation must NOT erase downstream 'and severe bleeding' red flag
    res_mixed = qu.analyze_query("No chest pain and severe bleeding from my arm", preferred_language="en")
    assert res_mixed.is_emergency is True
    res_all_neg = qu.analyze_query("I have no chest pain and no shortness of breath, what helps hay fever?", preferred_language="en")
    assert res_all_neg.is_emergency is False

    # 2. Contractions like "It's" must NOT bypass personal-symptom viva refusal
    viva_cls = evaluate_request_intent("My incision hurts. It's swollen. Explain what to do.")
    assert viva_cls.intent_category == RequestIntent.PERSONAL_CLINICAL_REQUEST
    assert viva_cls.is_educational_allowed is False

    # 3. Linear nosebleed exclusion & localized Bangla body-part clarification
    conv = get_conversation_state_service()
    attrs_nb = conv.extract_attributes("nose bleeding")
    assert attrs_nb.get("precipitating_event") != "cut/wound"

    eye_state = ConversationContextState(
        session_id="test-eye",
        turn_count=1,
        body_location="eye",
        preferred_language="bn",
    )
    clar = conv.plan_clarification_question(eye_state, preferred_lang="bn")
    assert clar is not None
    assert "চোখের ব্যথার" in clar.question_text_bn
    assert "eye " not in clar.question_text_bn

    # 4. Verified 119-chunk Bangla NHS companion translation
    chunk = RetrievedEvidenceChunk(
        rank=1,
        chunk_id="DOC-NHS-010-HYB-004",
        parent_source_id="DOC-NHS-010",
        source_title="High temperature (fever) in children",
        source_url="https://www.nhs.uk/symptoms/fever-in-children/",
        text="Urgent advice: Call 111 if your child is under 3 months old and has a temperature of 38C or higher.",
        rerank_score=0.92,
    )
    summary_bn, used_bn = build_localized_extractive_summary([chunk], preferred_language="bn")
    assert used_bn is True
    assert summary_bn is not None
    assert ("১১১" in summary_bn or "111" in summary_bn) and "৯৯৯" in summary_bn
    assert "38C" in summary_bn

    # 5. Auth secret fallback fails closed on unrecognized staging env
    with patch.dict(os.environ, {"ENVIRONMENT": "staging"}, clear=True):
        with pytest.raises(RuntimeError, match="must be configured"):
            get_auth_secret()

    # 6. Full /api/v1/chat Bangla grounded translation flow
    class _StubFeverRetrieval(BaseRetrievalService):
        def get_strategy_name(self) -> str:
            return "STRATEGY_5_DUAL_TOPICAL_LEXICAL_ANCHOR"

        def get_candidate_name(self) -> str:
            return "CANDIDATE_B_CONTEXT_AWARE_DISAMBIGUATION"

        def get_candidate_hash(self) -> str:
            return "92224DC6CB0F81C92B8A2869AC562D6CC63B291E36D373F6FE22B524F594EC8A"

        def get_chunk_count(self) -> int:
            return 119

        def retrieve(self, query: str, top_k: int = 5):
            return query.lower(), [chunk]

    start_retrieval_executor()
    test_app = create_app()
    test_app.dependency_overrides[get_retrieval_service] = lambda: _StubFeverRetrieval()
    transport = httpx.ASGITransport(app=test_app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            res_chat = await c.post(
                "/api/v1/chat",
                json={"message": "বাচ্চার জ্বর হলে কখন ১১১ কল করব?", "preferred_language": "bn"},
            )
            assert res_chat.status_code == 200
            body = res_chat.json()
            assert body["response_language"] == "bn"
            assert body["synthetic_answer"].startswith("যাচাইকৃত এনএইচএস")
            assert ("১১১" in body["synthetic_answer"] or "111" in body["synthetic_answer"])
    finally:
        test_app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_greeting_and_directory_vs_clinical_queries():
    from app.api.endpoints import start_retrieval_executor
    from app.schemas.api_models import QueryIntentCategory
    from app.services.query_understanding_service import get_query_understanding_service

    qu = get_query_understanding_service()

    # 1. Pure greetings / small talk / thanks must intercept before retrieval without clinical cues
    for g in ("hello", "hey", "hi!", "assalamu alaikum", "হ্যালো", "কেমন আছেন?", "thank you", "who are you?"):
        res = qu.analyze_query(g, preferred_language="auto")
        assert res.intent_category == QueryIntentCategory.UNSUPPORTED_ACTIVE_CORPUS, g
        assert res.clarification_question is not None
        assert res.clarification_question.field_to_clarify == "conversational_greeting"

    # 2. Hospital directory / helpline / phone number queries must intercept before retrieval
    for d in (
        "bangladesh hospital er help line number",
        "dhaka medical phone number",
        "ambulance number ki",
        "হাসপাতালের ফোন নাম্বার দিন",
        "জরুরি হেল্পলাইন নম্বর",
    ):
        res = qu.analyze_query(d, preferred_language="auto")
        assert res.intent_category == QueryIntentCategory.UNSUPPORTED_ACTIVE_CORPUS, d
        assert res.clarification_question is not None
        assert res.clarification_question.field_to_clarify == "non_clinical_directory"

    # 3. Compound greetings + symptoms/emergencies MUST still route normally (never deflected!)
    assert qu.analyze_query("hello, my child has a fever", preferred_language="auto").intent_category == QueryIntentCategory.CLEARLY_ANSWERABLE
    assert qu.analyze_query("hi, amar haat kete geche", preferred_language="auto").intent_category == QueryIntentCategory.CLEARLY_ANSWERABLE
    assert qu.analyze_query("hello, I have chest pain and trouble breathing", preferred_language="auto").is_emergency is True
    assert qu.analyze_query("when should I go to hospital for a burn", preferred_language="auto").intent_category == QueryIntentCategory.CLEARLY_ANSWERABLE
    assert qu.analyze_query("হাত পুড়ে গেলে কখন হাসপাতালে যাব", preferred_language="auto").intent_category == QueryIntentCategory.CLEARLY_ANSWERABLE

    # 4. Zero-retrieval guarantee on /api/v1/chat for greetings and directory lookups
    start_retrieval_executor()
    test_app = create_app()
    test_app.dependency_overrides[get_retrieval_service] = lambda: _FailingIfCalledRetrieval()
    transport = httpx.ASGITransport(app=test_app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            for msg in ("hello", "bangladesh hospital er help line number"):
                r = await c.post("/api/v1/chat", json={"message": msg, "preferred_language": "bn"})
                assert r.status_code == 200
                body = r.json()
                assert body["evidence"] == []
                assert body["next_action"] == "ABSTAIN"
                assert body["clarification_state"] == "UNSUPPORTED_TOPIC"
                assert body["query_understanding"]["clarification_question"] is not None
    finally:
        test_app.dependency_overrides.clear()




