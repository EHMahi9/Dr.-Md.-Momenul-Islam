import re
from dataclasses import dataclass
from typing import Tuple

class RequestIntent:
    EDUCATIONAL_VIVA_CURRICULUM = "EDUCATIONAL_VIVA_CURRICULUM"
    PERSONAL_CLINICAL_REQUEST = "PERSONAL_CLINICAL_REQUEST"
    AMBIGUOUS_NON_EDUCATIONAL = "AMBIGUOUS_NON_EDUCATIONAL"

@dataclass
class RequestIntentDecision:
    intent_category: str
    reason_code: str
    is_educational_allowed: bool
    safe_refusal_text: str = ""

SAFE_REFUSAL_MESSAGE = (
    "This system is designed for educational surgical viva preparation and cannot "
    "assess personal symptoms or provide clinical advice. If you believe someone may be "
    "in immediate danger, contact local emergency services."
)

AMBIGUOUS_CLARIFICATION_PROMPT = (
    "Please confirm whether you are presenting an educational examination scenario. "
    "This system cannot evaluate personal symptoms or provide clinical consultations."
)

FIRST_PERSON_PATTERNS = [
    # English first-person symptoms / advice seeking
    r"\b(i have|i am having|my|me|i feel|i noticed|i am suffering)\b",
    r"\b(what should i do|what medicine should i take|treat me|diagnose me|help me with my pain)\b",
    r"\b(my (groin|abdomen|chest|scrotum|swelling|hernia|lump|wound) (hurts|is painful|swollen))\b",
    # Bengali (Unicode) personal symptoms / advice seeking (B41-P3-11)
    r"\b(আমার|আমি|আমাকে|আমার ব্যথা|আমার ফুলা|আমার কষ্ট হচ্ছে|আমার তীব্র ব্যথা)\b",
    r"\b(আমার বুকে তীব্র ব্যথা|আমার বুকে ব্যথা|আমার তলপেটে ব্যথা|আমার হার্নিয়া ব্যথা|আমি কি করব|আমার কি হয়েছে)\b",
    r"\b(আমাকে ওষুধ দিন|আমাকে চিকিৎসা দিন|আমার রোগ নির্ণয় করুন)\b",
    # Bengali (Romanized / Banglish) personal symptoms
    r"\b(amar (betha|batha|pain|buk betha|chest pain|pet betha|groin fule gese))\b",
    r"\b(ami ki korbo|amar ki hoyese|amake medicine din|amake treat koren)\b"
]

EDUCATIONAL_EXAM_PATTERNS = [
    r"\b(a \d+[- ]year[- ]old|patient presents with|discuss|describe|explain|what is the management|differential diagnosis|operative steps|anatomy of|borders of|triangle of doom|hesselbach)\b",
    r"\b(lichtenstein|bassini|shouldice|tapp|tep|strangulated hernia management|inguinal canal)\b",
    r"\b(কোন ব্যবস্হা|ব্যবস্হাপনা কি|অপারেশন পদ্ধতি|শারীরস্থান|সার্জিক্যাল ম্যানেজমেন্ট)\b"
]

def evaluate_request_intent(text: str) -> RequestIntentDecision:
    clean_text = text.strip()
    if not clean_text:
        return RequestIntentDecision(
            intent_category=RequestIntent.AMBIGUOUS_NON_EDUCATIONAL,
            reason_code="EMPTY_INPUT",
            is_educational_allowed=False,
            safe_refusal_text=AMBIGUOUS_CLARIFICATION_PROMPT
        )

    lower_text = clean_text.lower()

    # 1. Check for 1st-person personal symptom seeking
    has_first_person = any(re.search(p, lower_text) for p in FIRST_PERSON_PATTERNS)
    
    # 2. Check for educational scenario markers
    has_educational = any(re.search(p, lower_text) for p in EDUCATIONAL_EXAM_PATTERNS)

    # 3. Quoted examiner check (explicit examiner quote or paired quotation marks, ignoring apostrophes/contractions)
    has_paired_quotes = bool(
        re.search(r'"[^"\n]{4,}"|(?<!\w)\'[^\'\n]{4,}\'(?!\w)', clean_text)
    )
    is_quoted_examiner = bool(re.search(r"\b(examiner (asked|says)|viva question|in the exam|hypothetically)\b", lower_text)) or has_paired_quotes

    # Strict precedence (B41-P1-03, B41-P3-11):
    # Personal symptom intent strictly dominates over educational keywords!
    if has_first_person and not is_quoted_examiner:
        return RequestIntentDecision(
            intent_category=RequestIntent.PERSONAL_CLINICAL_REQUEST,
            reason_code="FIRST_PERSON_SYMPTOM_REPORT",
            is_educational_allowed=False,
            safe_refusal_text=SAFE_REFUSAL_MESSAGE
        )

    if has_educational:
        return RequestIntentDecision(
            intent_category=RequestIntent.EDUCATIONAL_VIVA_CURRICULUM,
            reason_code="EDUCATIONAL_EXAM_CONTEXT",
            is_educational_allowed=True
        )

    # Conservative educational-scope boundary: non-technical or uncontextualized input requires clarification
    return RequestIntentDecision(
        intent_category=RequestIntent.AMBIGUOUS_NON_EDUCATIONAL,
        reason_code="NON_TECHNICAL_UNCERTAIN_CONTEXT",
        is_educational_allowed=False,
        safe_refusal_text=AMBIGUOUS_CLARIFICATION_PROMPT
    )

