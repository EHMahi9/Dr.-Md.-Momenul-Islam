"""
Query Understanding, Ambiguity Classification, and Conversational Clarification Service.
Phase 7A Track B Foundation.

Deterministic non-diagnostic query understanding:
1. Language detection (English, Native Bangla, Banglish).
2. Intent & sufficiency classification:
   - CLEARLY_ANSWERABLE
   - UNDERSPECIFIED_AMBIGUOUS
   - UNSUPPORTED_ACTIVE_CORPUS
   - POTENTIALLY_EMERGENCY
3. Red-flag emergency detection (safety-first routing).
4. Structured clarification question generation.
5. Evidence presentation policy determination.
"""

import re
from typing import List, Optional, Dict, Any, Tuple
from app.schemas.api_models import (
    QueryIntentCategory,
    EvidenceSufficiencyState,
    ClarificationQuestion,
    EmergencyAdvice,
    QueryUnderstandingResult
)

# ---------------------------------------------------------------------------
# 1. Corpus Domain & Out-of-Domain Lexicons (14 NHS Conditions)
# ---------------------------------------------------------------------------
# Active 14 NHS Conditions:
# DOC-NHS-004: Asthma
# DOC-NHS-005: Burns and scalds
# DOC-NHS-006: Cuts and grazes
# DOC-NHS-007: Dehydration
# DOC-NHS-008: Diarrhoea and vomiting
# DOC-NHS-009: Headaches
# DOC-NHS-010: High temperature (fever) in children
# DOC-NHS-011: Anaphylaxis
# DOC-NHS-012: Chest pain
# DOC-NHS-013: Symptoms of a stroke
# DOC-NHS-014: Sepsis
# DOC-NHS-015: Meningitis
# DOC-NHS-016: Nosebleed
# DOC-NHS-017: Allergic rhinitis / Hay fever

# Specific Out-of-Domain condition keywords (NOT in active 14 NHS conditions)
def _bn(pat: str) -> str:
    """Wraps a Native Bangla pattern with Bengali Unicode word boundaries so substrings like রিলিভার never match লিভার."""
    return rf"(?<![\u0980-\u09FF])(?:{pat})(?![\u0980-\u09FF])"


UNSUPPORTED_CONDITION_PATTERNS = [
    (rf"\b(diabetes|diabetic|diabitis|insulin|blod\s*sugar|blood\s*sugar|shuker|sugar)\b|{_bn('ডায়াবেটিস|ডায়াবেটিস|ডায়বেটিস|ইনসুলিন|ব্লাড\\s*সুগার|সুগার\\s*কন্ট্রোল')}", "Diabetes / Blood Sugar", "ডায়াবেটিস / রক্তের শর্করা"),
    (rf"\b(chickenpox|waterpox|jolboshonto|guti\s*boshonto)\b|{_bn('জলবসন্ত|গুটিবসন্ত')}", "Chickenpox", "জলবসন্ত"),
    (rf"\b(tooth|teeth|toothache|tooth\s*ake|daat|dant|dante|dath|dat|dentist|cavity|root\s*canal)\b|{_bn('দাঁত|দাঁতে|দাঁতের|দাত|দাতের|ক্যাভিটি|রুট\\s*ক্যানেল|রুট\\s*ক্যানাল|ডেন্টাল')}", "Dental / Toothache", "দাঁত ও মাড়ির সমস্যা"),
    (rf"\b(piles|hemorrhoid|hemorrhoids|gosh|arsho)\b|{_bn('পাইলস|অর্শ')}", "Hemorrhoids / Piles", "পাইলস / অর্শ"),
    (rf"\b(cancer|tumor|chemotherapy|radiation|chemo)\b|{_bn('ক্যান্সার|ক্যান্সারের|টিউমার|কেমোথেরাপি|কেমোথেরাপির|রেডিয়েশন')}", "Oncology / Cancer", "ক্যান্সার / টিউমার"),
    (rf"\b(pregnancy|pregnant|garbhoboti|garbhodharon|miscarriage|trimester|labor\s*pain|delivery)\b|{_bn('গর্ভবতী|গর্ভধারণ|প্রেগন্যান্ট|গর্ভপাত|প্রসব|ডেলিভারি')}", "Obstetrics / Pregnancy", "গর্ভাবস্থা সংক্রান্ত"),
    (rf"\b(kidney\s*stone|pathuri|dialysis)\b|{_bn('কিডনি\\s*পাথর|ডায়ালাইসিস|ডায়ালাইসিস')}", "Nephrology / Kidney Stone", "কিডনি পাথর / ডায়ালাইসিস"),
    (rf"\b(jaundice|jaundce|jondis|hepatitis|liver|kamla)\b|{_bn('জন্ডিস|হেপাটাইটিস|লিভার')}", "Hepatology / Jaundice", "জন্ডিস / লিভার সংক্রান্ত"),
    (rf"\b(hypertension|high\s*pressure|blood\s*pressure)\b|{_bn('উচ্চ\\s*রক্তচাপ|হাই\\s*প্রেসার')}", "Hypertension / Blood Pressure Management", "উচ্চ রক্তচাপ"),
    (rf"\b(glaucoma|cataract|chani|chhani|phaco)\b|{_bn('ছানি|চোখের\\s*ছানি|গ্লুকোমা')}", "Ophthalmology / Eye Surgery", "চোখের ছানি / গ্লুকোমা"),
    (rf"\b(fracture|frac\s*ture|harbhanga|bhanga\s*har|bone\s*broken)\b|{_bn('হাড়\\s*ভাঙা|হাড়\\s*ভাঙা|হাড়\\s*ভে[ঙং]গে|ফ্র্যাকচার')}", "Bone Fracture", "হাড় ভাঙা"),
]

# Non-clinical hospital directory, phone number, helpline, address, or appointment lookups
DIRECTORY_HELPLINE_PATTERNS = [
    rf"\b(?:help\s*line|helpline|hotline|call\s*center|customer\s*care|telemedicine\s*number)\b|{_bn('হেল্পলাইন|হটলাইন')}",
    r"\b(?:phone|mobile|cell|telephone|contact|ambulance|emergency|hospital|clinic|medical|doctor)\s*(?:er\s*)?(?:phone\s*|mobile\s*|contact\s*)?(?:number|numbers|numbar|namber|no\.?)\b",
    r"\b(?:hospital|clinic|medical|doctor)\s*(?:er\s*)?(?:address|location|kothay|appointment|serial|booking|timing)\b",
    rf"(?:{_bn('হাসপাতাল|হাসপাতালের|হসপিটাল|ক্লিনিক|মেডিকেল|অ্যাম্বুলেন্স|ডাক্তার|ডাক্তারের')}).*(?:{_bn('নাম্বার|নম্বর|ফোন|মোবাইল|ঠিকানা|লোকেশন|কোথায়|অ্যাপয়েন্টমেন্ট|সিরিয়াল')})",
]

# Pure conversational greetings / small talk / identity / thanks (only when no clinical symptom cue is present)
CONVERSATIONAL_GREETING_RE = re.compile(
    rf"(?:^\s*(?:hello+|helo+|hlo|hi+|hii+|hey+|heyy+|yo+|ok(?:ay)?|thanks?|thank\s*you|thx|ty|"
    rf"good\s*(?:morning|afternoon|evening|night)|how\s+are\s+you|who\s+are\s+you|what\s+are\s+you|"
    rf"what\s+can\s+you\s+do|help\s*(?:me)?|ass?alam[u\s]*alaikum|assalamualaikum|salam|walaikum|"
    rf"nomoshkar|namaskar|kemon\s*ach(?:o|en)|valo\s*ach(?:o|en)|dhonnobad|bye|goodbye)"
    rf"(?:[\s,!?.]+(?:doctor|dr\.?|sir|madam|bro|vai|bhai|apu|friend|how\s+are\s+you|what\s+can\s+you\s+do))?[\s!.,?]*$|"
    rf"^\s*(?:{_bn('হ্যালো|হেলো|হাই|সালাম|আসসালামু\\s*আলাইকুম|নমস্কার|কেমন\\s*(?:আছেন|আছো|আছ)|ভালো\\s*আছেন|আপনি\\s*কে|কিভাবে\\s*সাহায্য\\s*করবেন|ধন্যবাদ|শুভেচ্ছা|বিদায়|ঠিক\\s*আছে|আচ্ছা')})[\s!.,?।]*$)",
    re.IGNORECASE,
)

# Guard against misclassifying real clinical / symptom questions containing greetings or 'hospital'
_CLINICAL_CUE_RE = re.compile(
    rf"\b(?:pain|ache|aching|fever|fevr|temp(?:erature)?|burn|scald|cut|bleed(?:ing)?|blood|cough|breath(?:e|ing)?|"
    rf"wheez(?:e|ing)?|rash|blister|sting|bite|vomit(?:ing)?|diarrh?[eo]+a|dehydrat(?:ed|ion)|headache|migraine|"
    rf"heartburn|reflux|stroke|sepsis|meningitis|anaphylaxis|nosebleed|hay\s*fever|allergy|swollen|swelling|"
    rf"dizzy|faint(?:ed|ing)?|unconscious|chok(?:e|ing)|inhaler|reliever|spacer|medicine|pill|tablet|dose|"
    rf"symptom|symptoms|first\s*aid|injury|sprain|wound|chest|throat|stomach|head|eye|ear|nose|"
    rf"betha|byatha|batha|jor|jwor|rokto|rokt|rkt|kete|pure|shash|sas|fola|kamor|kashi|chulkani|oshudh)\b|"
    rf"(?:{_bn('ব্যথা|ব্যাথা|জ্বর|রক্ত|রক্তপাত|কাটা|কেটে|পোড়া|পুড়ে|শ্বাস|শ্বাসকষ্ট|ফোলা|কামড়|বমি|ডায়রিয়া|পায়খানা|মাথাব্যথা|ওষুধ|চিকিৎসা|লক্ষণ|উপসর্গ|হাঁপানি|অ্যাজমা|অ্যালার্জি')})",
    re.IGNORECASE,
)

# Emergency Red-Flag Patterns (English, Banglish, Native Bangla)
_APOSTROPHE_TRANS = str.maketrans({"\u2019": "'", "\u2018": "'", "`": "'"})
_NEG_SYMPTOM_ATOM_PLAIN = (
    r"(?:chest\s+pain|heart\s+attack|angina|shortness\s+of\s+breath|trouble\s+breathing|"
    r"difficulty\s+breathing|breathing\s+difficulty|bleeding|fainting|unconsciousness|"
    r"stroke|sepsis|meningitis|anaphylaxis|paralysis|rash)"
)
_NEG_SYMPTOM_ATOM = rf"(?:any\s+|severe\s+|heavy\s+|acute\s+|sudden\s+)?{_NEG_SYMPTOM_ATOM_PLAIN}"
_NEGATED_RED_FLAG_RE = re.compile(
    rf"\b(?:do\s+not\s+have|don'?t\s+have|dont\s+have|didn'?t\s+have|no|not\s+having|without(?:\s+any)?|never\s+had|denies|denied)\s+"
    rf"{_NEG_SYMPTOM_ATOM}(?:\s*(?:,|or|nor)\s*(?:any\s+)?{_NEG_SYMPTOM_ATOM_PLAIN})*\b",
    re.IGNORECASE,
)
_BN_NEGATED_RED_FLAG_RE = re.compile(
    r"(?:\b(?:buk(?:e|ey|\s*e)?\s*(?:betha|byatha|chap)|shash\s*(?:nite\s*)?(?:kosto|koshto|somossa)|sas\s*(?:nite\s*)?kosto|shashkoshto|rokto(?:pat)?)\s+(?:nai|nei|hoy\s*nai)\b|"
    r"(?:বুকের?\s*(?:ব্যথা|ব্যাথা|চাপ)|শ্বাস\s*(?:কষ্ট|কস্ট|নিতে\s*সমস্যা)|সাস\s*(?:কষ্ট|কস্ট)|শ্বাসকষ্ট|রক্তপাত)\s*(?:নেই|নাই|হয়\s*নি|হয়নি))",
    re.IGNORECASE,
)
_PURE_EDUCATIONAL_QUERY_RE = re.compile(
    r"^\s*(?:what\s+(?:is|are)|define|explain|meaning\s+of)\s+(?:a\s+|an\s+|the\s+)?"
    r"[a-z][a-z\s\-]{1,45}\??\s*$",
    re.IGNORECASE,
)
_PATIENT_DISTRESS_RE = re.compile(
    r"\b(?:i|i'm|im|my|me|we|our|he|she|father|mother|child|baby|patient|having|feel|feeling|have|has|"
    r"pain|ache|bleeding|breathe|breathing|faint|fainted|unconscious|crushing|heavy|severe|cannot|can't|won't)\b",
    re.IGNORECASE,
)


def normalize_safety_text(text: str) -> str:
    """Normalizes apostrophes and strips explicitly negated symptom clauses before red-flag checks."""
    cleaned = (text or "").translate(_APOSTROPHE_TRANS)
    cleaned = _NEGATED_RED_FLAG_RE.sub(" ", cleaned)
    cleaned = _BN_NEGATED_RED_FLAG_RE.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def is_pure_educational_query(text: str) -> bool:
    """Returns True only for abstract definition questions lacking first-person/acute symptom context."""
    normalized = (text or "").translate(_APOSTROPHE_TRANS).strip()
    if not _PURE_EDUCATIONAL_QUERY_RE.match(normalized):
        return False
    return not _PATIENT_DISTRESS_RE.search(normalized)


EMERGENCY_RED_FLAG_PATTERNS = [
    # Chest pain with red flags, radiation, or severe acute Banglish/Bangla cardiac cues
    (r'(buk|buke|bukey|buk\s*e|chest|বুক|বুকে).*(bam\s*h[a]?at|left\s*arm|leftarm|jaw|chowal|ghor|heavy|crushing|crushng|chape|chap\s*lagche|chap|prochondo|tibro|radiation|radiating|gham|বাম\s*হাত|বাঁ\s*হাত|চোয়াল|ঘাম|ভারী|চাপ|তীব্র|তিব্র)', "Potential Acute Cardiac Event / Heart Attack Red Flag", "সম্ভাব্য হৃদরোগজনিত জরুরি অবস্থা"),
    (r'(severe|crushing|crushng|heavy|unbearable|prochondo|tibro|তীব্র|তিব্র).*(chest\s*pain|chestpain|buk\s*e\s*betha|buke\s*betha|bukey?\s*byatha|বুকের?\s*ব্যথা|বুকের?\s*ব্যাথা)', "Severe Acute Chest Pain", "তীব্র বুকে ব্যথা"),
    (r'(buk|buke|bukey|buk\s*e).*(prochondo|tibro)\s*(betha|byatha|chap)', "Severe Acute Chest Pain", "তীব্র বুকে ব্যথা"),

    # Respiratory crisis / severe dyspnea / asthma attack not responding
    (r"(s?hash\s*nite\s*(?:par[cs]h?i\s*na|prchi\s*na|kosto|koshto|koshtho|somossa)|sas\s*nite\s*(?:par[cs]h?i\s*na|kosto)|shashnite\w*|shash\s*bondho|shashkosto|shashkoshto|prochondo\s*shash|dom\s*nite\s*(?:par[cs]h?i\s*na|kosto)|(?:can't|cant|cannot|can\s+not|unable\s+to|hard\s+to)\s*breathe|cantbreathe|trouble\s+breathing|struggling\s+to\s+breathe|shortness\s+of\s*breath|blue\s*lips|lips\s+going\s+blu|thot\s*neel|[শস]্বাস\s*[কশ][ষস][্টট][ো]?|সাস\s*[কশ][ষস]?[্টট][ো]?|সাসকস্ট|শ্বাসকষ্ট|[শস]্বাস\s*নিতে\s*(?:পারছি\s*না|কষ্ট|কস্ট)|নিঃশ্বাস\s*নিতে\s*পারছি\s*না|নিশ্বাস\s*(?:নিতে\s*(?:খুব\s*)?[কশ][ষস][্টট]|বন্ধ)|দম\s*(?:নিতে\s*(?:কষ্ট|কস্ট)|ফুরায়)|[শস]্বাস\s*বন্ধ|ঠ[োৌ]ট\s*নীল)", "Severe Acute Respiratory Distress", "তীব্র শ্বাসকষ্ট"),

    # Leg pain + shortness of breath (Word-bounded so 'pani' or 'হাপানির' never triggers 'pa')
    (rf"(?:\b(paye|pa|leg|calf)\b|{_bn('পা|পায়ে|পায়ের')}).*(?:\b(shash|breathing|shortness)\b|(?:\bshash\b.*kosto)|{_bn('শ্বাস|শ্বাসকষ্ট|দম')})", "Unilateral Leg Pain with Dyspnea (PE/DVT Red Flag)", "পায়ে ব্যথাসহ শ্বাসকষ্ট"),
    (rf"(?:\b(shash|breathing|shortness)\b|{_bn('শ্বাস|শ্বাসকষ্ট|দম')}).*(?:\b(paye|pa|leg|calf)\b|{_bn('পা|পায়ে|পায়ের')})", "Dyspnea with Leg Symptoms (PE/DVT Red Flag)", "শ্বাসকষ্টসহ পায়ের উপসর্গ"),

    # Anaphylaxis / Airway compromise
    (r'(gola\s*(?:ph|f)ule|throat\s*(?:is\s*)?closing|throatis\s*closing|tongue\s*swelling|ji[e]?b\s*(?:ph|f)ule|গলা\s*ফুলে|জিভ\s*ফুলে|গলা\s*আটকে|শ্বাস\s*আটকে)', "Airway Compromise / Acute Anaphylaxis", "শ্বাসনালী ফুলে যাওয়া / অ্যানাফিল্যাক্সিস"),

    # Neurological / Stroke / Meningitis stiff neck red flag
    (r'(mukh\s*beke|face\s*droop|ek\s*pashe\s*obosh|paralysis|slurred\s*speech|kotha\s*joray|মুখ\s*বেঁকে|মুখ\s*বেকে|একপাশে\s*অবশ|প্যারালাইসিস|কথা\s*জড়িয়ে|ঘাড়\s*শক্ত|stiff\s*neck)', "Acute Neurological / Stroke / Meningitis Red Flag", "স্নায়বিক বা জরুরি মেনিনজাইটিস সতর্কতা"),

    # Uncontrolled severe hemorrhage / Unconsciousness
    (r"(behosh|unconscious|fainted|(?:rokto|rokt|rkt)\s*b[no]{1,2}dh[oa]?\s*(?:hocch?e|hocce|hoitese)\s*na|(?:won't|wont|will\s+not)\s+stop\s+bleeding|bleeding.*(?:won't|wont)\s+stop|severe\s+bleeding|massive\s*bleeding|অজ্ঞান|বেহুঁশ|রক্ত(?:পাত)?\s*বন্ধ\s*(?:হচ্ছে|হইতেছে|হয়)\s*না)", "Severe Hemorrhage or Altered Consciousness", "অনিয়ন্ত্রিত রক্তপাত বা অচেতন অবস্থা"),
]

# Specific In-Corpus Clinical Topic Patterns (Unambiguous First Aid queries)
SPECIFIC_IN_CORPUS_PATTERNS = [
    r'\b(pure\s*geche|puregese|puira\s*gese|gorom\s*tel|gorm?\s*pani|gormpani|burn|brn|scald|sclad|blister|blistering|cool\s*running\s*water)\b|(পুড়ে\s*গেছে|পুড়েগেসে|পুড়ছে|পুড়ে|ফোসকা|ঝলসে|গরম\s*পানি|গরম\s*তেল|ঠান্ডা\s*পানি)',
    r'\b(kete\s*rokt|kete\s*geche|ketegese|haatkete|churi\s*diye\s*kete|glass\s*cut|papercut|blade|bleeding\s*cut|bandage|bendage|dressing)\b|(কেটে\s*রক্ত|কেটে\s*গেছে|কেটে\s*গছে|ছুরি\s*দিয়ে\s*কেটে|ব্যান্ডেজ|রক্ত\s*পড়ছে|রক্ত\s*পরছে|রক্ত\s*বের\s*হচ্ছে|কাটা|কাট\s*লেগেছে)',
    r'\b(na?ak\s*diye\s*rokt|nakdiye|nak\s*theke\s*rkt|nosebleed|nose\s*blead|nose\s*bleeding|lean\s*forward)\b|(নাক\s*দিয়ে\s*রক্ত|নাক\s*থেকে\s*রক্ত|নাক\s*থেইকে\s*রক্ত|নাক\s*দিয়া\s*রক্ত)',
    r'\b(anaphylaxis|antihistamine|rhinitis|hay\s*fever|sneezes|runny\s*nose)\b|(অ্যানাফিল্যাক্সিস|অ্যালার্জি|এলার্জি|হাঁচি|হাচি)',
    r'\b(asthma|azma|hapani|hapanir|in\s*haler|inhailer|inhaler|reliever|reliver|spacer|puffs)\b|(হাঁপানি|হাপানি|অ্যাজমা|ইনহেলার|রিলিভার)',
    r'\b(bacc?ha.*(jor|jwor|fever)|baccharjor|shishu.*jwor|fevr|temperature.*children)\b|(বাচ্চা.*জ্বর|শিশু.*জ্বর|জ্বর.*১১১)',
    r'\b(paracetamol|tension\s*head\s*ache|tenshon|hedache|headache\s*diary|ek\s*pashe.*dopdop|dopdop.*b[eya]+t?ha|mathabetha.*(rest|nhs)|migraine)\b|(প্যারাসিটামল|মাইগ্রেন|দপদপ)',
    r'\b(buk\s*jole|heartburn|reflux|dhekur)\b|(খাওয়ার\s*পর.*বুক\s*জ্বলে|বুক\s*জ্বলে|টক\s*ঢেকুর)',
    r'\b(meningitis|glass\s*tumbler|sepsis|stroke|FAST\s*test)\b|(মেনিনজাইটিস|সেপসিস|স্ট্রোক)',
    r'\b(diarrh?[eo]+a|dayria|patla\s*payk?hana|patlapaykana|vomit+ing|dehydrat[io]*n|panishunnota|pani\s*shunnota|ORS|fluids|oral\s*rehydration)\b|(ডায়রিয়া|ডায়রিয়া|পাতলা\s*পায়খানা|(?<!বমি\s)বমি(?!\s*বমি|\s*ভাব)|পানিশু?ন্যতা|ওরস্যালাইন|স্যালাইন)',
]

# Underspecified / Vague symptom patterns (Includes non-corpus eye pain & ambiguous Banglish/Bangla)
UNDERSPECIFIED_PATTERNS = [
    # Banglish anatomical pain (including chokh/chock/cok eye pain and buk/matha variants)
    (r'(amar\s+)?(paye|pa|haat|hat|hate|hatute|wrist|gora|komor|komore|pith|pithe|pet|pete|angul|angule|body|gaye|matha|mathaye|chock|chokh|chokhe|cok|buk|buke|bukey)\s*e?\s*(betha|byatha|byata|batha|beta|bata|khapani|kosto|koshto|problem|shomossha|chap|oshosti|oshosthi|discomfort)', "Underspecified Localized Pain"),
    (r'(bukebetha|bukbyatha|mathabetha|hatbyatha|chokhebetha)\b', "Underspecified Localized Pain"),
    (r'(amar\s+)?(paye|pa|haat|hate|hatute|komor|komore|pith|pithe|pet|pete|angul|angule|body|gaye|matha|mathaye|chock|chokh|chokhe|cok|buk|buke).*(betha|byatha|byata|batha|beta|bata|kosto|koshto|chap|oshosti|oshosthi|discomfort)\s*(korche|lagche|hocche|hocce)?', "Underspecified Localized Pain"),

    # English anatomical pain (including eye pain)
    (r'(i\s+have\s+)?(pain\s+in\s+my\s+|my\s+)?(leg|arm|foot|feet|hand|back|finger|waist|knee|wrist|shoulder|head|eye|chest|body)\s+(hurts|hirts|is\s+hurting|pain|aching|ache|discomfort)', "Underspecified Body Ache"),
    (r'i\s+have\s+pain\s+in\s+my\s+(leg|arm|foot|feet|hand|back|finger|waist|knee|wrist|shoulder|head|eye|chest|body)', "Underspecified Body Ache"),

    # Native Bangla anatomical pain (including চোখ/চোক এ ব্যথা)
    (r'(আমার\s+)?(পায়ে|পা|পায়ের|হাতে|হাত|হাতের|হাঁটুতে|হাঁটু|পায়ের\s*পাতায়|কোমরে|কোমর|পিঠে|পিঠ|পেটে|পেট|বুকে|বুক|মাথায়|মাথা|মাথাটা|চোখে|চোক\s*এ|চোখটা|শরীরে|শরীর|শরিরে).*(ব্যথা|ব্যাথা|যন্ত্রণা|কষ্ট|কস্ট|সমস্যা|অস্বস্তি|চাপ|ভারি|বমি\s*বমি)', "Underspecified Localized Pain"),
    (r'(হাতে|পায়ে|বুকে|মাথায়|চোখে|শরীরে)\s*(ব্যথা|ব্যাথা|অস্বস্তি|কস্ট)\s*(পাচ্ছি|করছে|হচ্ছে|লাগছে)', "Underspecified Localized Pain"),

    # Vague general malaise / unlocalized
    (r'(amar\s+)?(kharap\s*lagche|osustho\s*lagche|valona|valo\s*lagche\s*na|valolagtese\s*na|oshanti\s*lagche|feeling\s*sick|unwell|not\s*feeling\s*well|feels?\s+off|shorir\s*kemon|kemon\s*lagche|কেমন\s*জানি\s*লাগতেছে|একটু\s*সমস্যা\s*হচ্ছে|শরীরে?\s*ব্যাথা.*খারাপ\s*লাগছে)', "General Vague Malaise"),
]

# ---------------------------------------------------------------------------
# 2. Language Detection
# ---------------------------------------------------------------------------
def detect_query_language(text: str) -> str:
    """Detect whether text is native Bangla script, English, or Romanized Banglish."""
    if not text or not text.strip():
        return "en"
    bangla_chars = len(re.findall(r'[\u0980-\u09FF]', text))
    total_alpha = len(re.findall(r'[a-zA-Z\u0980-\u09FF]', text))
    if total_alpha == 0:
        return "en"
    if bangla_chars / total_alpha >= 0.40:
        return "bn"

    banglish_markers = [
        r'\b(amar|tumi|apni|korbo|lagche|hocche|hocce|hoise|hoitese|kivabe|kibhabe|kotokhon|oshudh|khabo|pani|rokt|rokto|rkt|rkto|betha|byatha|byata|batha|shash|sas|shas|shashnite\w*|matha|mathabetha|baccha|bacchar|baccar|shishur|jor|jwor|poka|pokar|moumachi|buk|buke|bukey|bukebetha|bukbyatha|haat|hat|haatkete|hatbyatha|ketegese|puregese|pa|paye|chock|chokh|chokhe|chokhebetha|cok|nak|theke|porch[eh]|porse|gola|golabyata|khushkhush|lobonpani|diye|kora|jay|kane|kanebetha|paykhana|paykana|patlapaykana|shokal|mochke|moske|kamor|kamr|churi|valo|valolagtese|diabitis|daat|harbhanga|jondis|nai|nei|assalamu|assalamualaikum|alaikum|salam|nomoshkar|kemon|achen|dhonnobad|shukriya|namber|numbar|thikana|tikana|kothay|haspatal)\b',
        r'\ber\b(?=\s+(?:help\s*line|helpline|hotline|number|namber|numbar|phone|address|thikana))',
    ]
    t_lower = text.lower()
    for m in banglish_markers:
        if re.search(m, t_lower):
            return "banglish"

    return "en"

def resolve_output_language(detected_lang: str, preferred_lang: Optional[str] = "auto") -> str:
    """
    Resolve target response language:
    - If preferred_lang is 'bn', returns 'bn'
    - If preferred_lang is 'en', returns 'en'
    - If preferred_lang is 'auto':
        - English -> 'en'
        - Native Bangla -> 'bn'
        - Banglish -> 'bn' (default clinical presentation language)
    """
    if preferred_lang in ["bn", "bangla", "বাংলা"]:
        return "bn"
    if preferred_lang in ["en", "english"]:
        return "en"
    
    # Auto logic
    if detected_lang == "en":
        return "en"
    return "bn"

# ---------------------------------------------------------------------------
# 3. Query Understanding & Ambiguity Classifier
# ---------------------------------------------------------------------------
class QueryUnderstandingService:
    """
    Deterministic Query Understanding & Clarification Engine for Clinical Intelligence.
    """
    
    def analyze_query(
        self,
        query: str,
        preferred_language: str = "auto",
        conversation_history: Optional[List[Dict[str, str]]] = None
    ) -> QueryUnderstandingResult:
        q_clean = query.strip()
        q_lower = q_clean.lower()
        detected_lang = detect_query_language(q_clean)
        resolved_resp_lang = resolve_output_language(detected_lang, preferred_language)
        
        # 1. Check for Emergency Red Flags (Highest Priority, negation-aware & contraction-normalized)
        safety_clean = normalize_safety_text(q_clean)
        safety_lower = safety_clean.lower()
        if not is_pure_educational_query(q_clean):
            for pattern, red_flag_desc, red_flag_bn in EMERGENCY_RED_FLAG_PATTERNS:
                if re.search(pattern, safety_lower, re.IGNORECASE) or re.search(pattern, safety_clean, re.IGNORECASE):
                    advice = EmergencyAdvice(
                        alert_title_en="CRITICAL: Emergency Medical Warning",
                        alert_title_bn="জরুরি সতর্কতা: অবিলম্বে জরুরি চিকিৎসা সহায়তা নিন",
                        action_advice_en=(
                            "Your query contains symptoms that may indicate a serious medical emergency "
                            f"({red_flag_desc}). Please call emergency services (999/112) or go to the nearest "
                            "Emergency Department / A&E immediately. Do not delay for online information."
                        ),
                        action_advice_bn=(
                            "আপনার উপসর্গে জরুরি চিকিৎসার লক্ষণ পাওয়া গেছে "
                            f"({red_flag_bn})। অনুগ্রহ করে অবিলম্বে জরুরি সেবা (৯৯৯) বা নিকটস্থ হাসপাতালের জরুরি বিভাগে যোগাযোগ করুন। "
                            "অনলাইনে উত্তরের অপেক্ষায় সময় নষ্ট করবেন না।"
                        )
                    )
                    return QueryUnderstandingResult(
                        query_raw=q_clean,
                        detected_language=detected_lang,
                        resolved_response_language=resolved_resp_lang,
                        intent_category=QueryIntentCategory.POTENTIALLY_EMERGENCY,
                        sufficiency_state=EvidenceSufficiencyState.EMERGENCY,
                        extracted_symptoms=[red_flag_desc],
                        red_flags_detected=[red_flag_desc],
                        is_emergency=True,
                        emergency_advice=advice,
                        evidence_presentation_policy="SHOW_EMERGENCY_OVERRIDE",
                        explanation=f"Emergency red-flag detected: {red_flag_desc}. Immediate safety routing triggered."
                    )
        
        # 2. Check for Specific Out-of-Corpus Conditions
        for pattern, cond_name, cond_bn in UNSUPPORTED_CONDITION_PATTERNS:
            if re.search(pattern, q_lower, re.IGNORECASE) or re.search(pattern, q_clean, re.IGNORECASE):
                clarification = ClarificationQuestion(
                    field_to_clarify="out_of_scope_condition",
                    question_text_en=(
                        f"This query appears to relate to '{cond_name}', which is not currently covered in our 14 NHS first-aid topics. "
                        "Please consult a qualified healthcare professional or visit the official NHS website for this condition."
                    ),
                    question_text_bn=(
                        f"এই প্রশ্নটি '{cond_bn}' সম্পর্কিত, যা বর্তমানে আমাদের ১৪টি এনএইচএস প্রাথমিক চিকিৎসা বিষয়ের অন্তর্ভুক্ত নয়। "
                        "এই বিষয়ের জন্য অনুগ্রহ করে একজন রেজিস্টার্ড চিকিৎসকের পরামর্শ নিন অথবা অফিসিয়াল স্বাস্থ্য নির্দেশিকা দেখুন।"
                    ),
                    options=(
                        ["অন্তর্ভুক্ত বিষয়গুলো দেখুন", "অন্য একটি প্রাথমিক প্রশ্ন করুন"]
                        if resolved_resp_lang == "bn"
                        else ["View covered conditions", "Ask another first-aid question"]
                    ),
                )
                return QueryUnderstandingResult(
                    query_raw=q_clean,
                    detected_language=detected_lang,
                    resolved_response_language=resolved_resp_lang,
                    intent_category=QueryIntentCategory.UNSUPPORTED_ACTIVE_CORPUS,
                    sufficiency_state=EvidenceSufficiencyState.UNSUPPORTED,
                    extracted_symptoms=[cond_name],
                    is_emergency=False,
                    clarification_question=clarification,
                    evidence_presentation_policy="SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION",
                    explanation=f"Query explicitly asks about '{cond_name}', which is outside the 14 active NHS conditions."
                )

        # 3. Check for specific first-aid topics (Unambiguous / Clearly answerable)
        is_specific_first_aid = False
        for pattern in SPECIFIC_IN_CORPUS_PATTERNS:
            if re.search(pattern, q_lower, re.IGNORECASE) or re.search(pattern, q_clean, re.IGNORECASE):
                is_specific_first_aid = True
                break

        has_clinical_signal = (
            is_specific_first_aid
            or any(re.search(p, q_lower, re.IGNORECASE) or re.search(p, q_clean, re.IGNORECASE) for p, _ in UNDERSPECIFIED_PATTERNS)
            or bool(_CLINICAL_CUE_RE.search(q_clean))
        )

        # 3b. Intercept non-clinical hospital directory / helpline / phone / address lookups
        if not is_specific_first_aid and not _CLINICAL_CUE_RE.search(q_clean):
            for pattern in DIRECTORY_HELPLINE_PATTERNS:
                if re.search(pattern, q_lower, re.IGNORECASE) or re.search(pattern, q_clean, re.IGNORECASE):
                    clarification = ClarificationQuestion(
                        field_to_clarify="non_clinical_directory",
                        question_text_en=(
                            "This assistant only provides general NHS first-aid information across 14 approved clinical topics and "
                            "cannot look up hospital phone numbers, local helplines, addresses, or appointments. "
                            "In an emergency, call your local emergency service directly (999 in Bangladesh/UK, 112 in EU, or 911 in the US)."
                        ),
                        question_text_bn=(
                            "এই সহায়কটি কেবল অনুমোদিত ১৪টি এনএইচএস প্রাথমিক চিকিৎসা বিষয়ের সাধারণ তথ্য দেয়; "
                            "কোনো হাসপাতালের ফোন নম্বর, স্থানীয় হেল্পলাইন, ঠিকানা বা অ্যাপয়েন্টমেন্টের তথ্য এখানে সংরক্ষিত নেই। "
                            "জরুরি অবস্থায় সরাসরি স্থানীয় জরুরি নম্বরে (বাংলাদেশ ও যুক্তরাজ্যে ৯৯৯) কল করুন অথবা নিকটস্থ হাসপাতালে যোগাযোগ করুন।"
                        ),
                        options=(
                            ["অন্তর্ভুক্ত বিষয়গুলো দেখুন", "অন্য একটি প্রাথমিক প্রশ্ন করুন"]
                            if resolved_resp_lang == "bn"
                            else ["View covered conditions", "Ask another first-aid question"]
                        ),
                    )
                    return QueryUnderstandingResult(
                        query_raw=q_clean,
                        detected_language=detected_lang,
                        resolved_response_language=resolved_resp_lang,
                        intent_category=QueryIntentCategory.UNSUPPORTED_ACTIVE_CORPUS,
                        sufficiency_state=EvidenceSufficiencyState.UNSUPPORTED,
                        extracted_symptoms=[],
                        is_emergency=False,
                        clarification_question=clarification,
                        evidence_presentation_policy="SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION",
                        explanation="Non-clinical hospital directory / helpline lookup intercepted before retrieval."
                    )

        # 3c. Intercept pure conversational greetings / small talk / thanks (never compound symptom messages)
        if not has_clinical_signal and CONVERSATIONAL_GREETING_RE.match(q_clean):
            clarification = ClarificationQuestion(
                field_to_clarify="conversational_greeting",
                question_text_en=(
                    "Hello! I provide evidence-grounded NHS first-aid guidance across 14 topics (including burns, cuts, "
                    "fever in children, nosebleeds, asthma, headaches, and emergency red flags). "
                    "Please describe a first-aid question or symptom in English, বাংলা, or Banglish."
                ),
                question_text_bn=(
                    "স্বাগতম! আমি অনুমোদিত ১৪টি এনএইচএস প্রাথমিক চিকিৎসা বিষয় (যেমন—পোড়া, কাটাছেঁড়া, শিশুদের জ্বর, "
                    "নাক দিয়ে রক্ত পড়া, হাঁপানি, মাথাব্যথা ও জরুরি সতর্কতা) সম্পর্কে নির্ভরযোগ্য তথ্য দিতে পারি। "
                    "বাংলা, Banglish অথবা ইংরেজিতে আপনার প্রাথমিক চিকিৎসার প্রশ্নটি লিখুন।"
                ),
                options=(
                    ["অন্তর্ভুক্ত বিষয়গুলো দেখুন", "অন্য একটি প্রাথমিক প্রশ্ন করুন"]
                    if resolved_resp_lang == "bn"
                    else ["View covered conditions", "Ask another first-aid question"]
                ),
            )
            return QueryUnderstandingResult(
                query_raw=q_clean,
                detected_language=detected_lang,
                resolved_response_language=resolved_resp_lang,
                intent_category=QueryIntentCategory.UNSUPPORTED_ACTIVE_CORPUS,
                sufficiency_state=EvidenceSufficiencyState.UNSUPPORTED,
                extracted_symptoms=[],
                is_emergency=False,
                clarification_question=clarification,
                evidence_presentation_policy="SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION",
                explanation="Pure conversational greeting/identity input handled cleanly without retrieval."
            )

        # 4. Check for Underspecified / Vague Queries (e.g., 'amar paye betha')
        if not is_specific_first_aid:
            for pattern, vague_desc in UNDERSPECIFIED_PATTERNS:
                if re.search(pattern, q_lower, re.IGNORECASE) or re.search(pattern, q_clean, re.IGNORECASE):
                    # Determine body part or symptom
                    body_part = "body"
                    body_part_bn = "শরীরের"
                    if re.search(r'(paye|\bpa\b|leg|foot|feet|calf|knee|hatute|পা|পায়ে|পায়ের|হাঁটু|হাঁটুতে|পায়ের\s*পাতায়)', q_lower):
                        body_part = "leg/foot"
                        body_part_bn = "পা বা গোড়ালির"
                    elif re.search(r'(haat|hat|hate|arm|hand|wrist|হাতে|হাত|হাতের)', q_lower):
                        body_part = "arm/hand"
                        body_part_bn = "হাতের"
                    elif re.search(r'(chock|chokh|chokhe|cok|eye|চোখ|চোখে|চোক)', q_lower):
                        body_part = "eye"
                        body_part_bn = "চোখের"
                    elif re.search(r'(komor|komore|back|waist|কোমর|কোমরে|পিঠ|পিঠে)', q_lower):
                        body_part = "back/waist"
                        body_part_bn = "কোমর বা পিঠের"
                    elif re.search(r'(pet|pete|stomach|পেট|পেটে)', q_lower):
                        body_part = "abdomen/stomach"
                        body_part_bn = "পেটের"
                    elif re.search(r'(matha|head|মাথা|মাথায়|মাথাটা)', q_lower):
                        body_part = "head"
                        body_part_bn = "মাথার"
                    elif re.search(r'(buk|buke|chest|বুক|বুকে)', q_lower):
                        body_part = "chest"
                        body_part_bn = "বুকের"

                    if body_part == "head":
                        q_text_en = (
                            "To provide relevant information for head pain, could you specify the type? "
                            "Is it a throbbing pain on one side (migraine), tension across the forehead, or from a recent injury?"
                        )
                        q_text_bn = (
                            "মাথাব্যথার সঠিক তথ্যের জন্য অনুগ্রহ করে বিস্তারিত জানান: "
                            "এটি কি একপাশের তীব্র দপদপ করা ব্যথা (মাইগ্রেন), সাধারণ চাপযুক্ত মাথাব্যথা, নাকি মাথায় আঘাতের কারণে?"
                        )
                        opts = [
                            "একপাশে তীব্র ব্যথা (মাইগ্রেন)" if resolved_resp_lang == "bn" else "Throbbing on one side (Migraine)",
                            "সাধারণ চাপযুক্ত মাথাব্যথা" if resolved_resp_lang == "bn" else "Tension headache",
                            "মাথায় আঘাত" if resolved_resp_lang == "bn" else "Head injury"
                        ]
                    elif body_part == "eye":
                        q_text_en = (
                            "Eye pain or irritation is not covered inside our 14 NHS first-aid topics. "
                            "Did something get into your eye, or do you have sudden vision changes or severe pain? If vision is affected, seek urgent medical care."
                        )
                        q_text_bn = (
                            "চোখের ব্যথা বা অস্বস্তি আমাদের ১৪টি এনএইচএস প্রাথমিক চিকিৎসা বিষয়ের অন্তর্ভুক্ত নয়। "
                            "চোখে কি কিছু পড়েছে, নাকি দৃষ্টিশক্তিতে পরিবর্তন বা তীব্র ব্যথা হচ্ছে? দৃষ্টিশক্তিতে সমস্যা হলে দ্রুত চিকিৎসকের পরামর্শ নিন।"
                        )
                        opts = (
                            ["অন্তর্ভুক্ত বিষয়গুলো দেখুন", "অন্য একটি প্রাথমিক প্রশ্ন করুন"]
                            if resolved_resp_lang == "bn"
                            else ["View covered conditions", "Ask another first-aid question"]
                        )
                    elif body_part == "chest":
                        q_text_en = (
                            "To provide relevant information for chest discomfort, could you specify what you are feeling? "
                            "Is it a mild burning/acid sensation after eating, or any breathing difficulty?"
                        )
                        q_text_bn = (
                            "বুকের অস্বস্তির সঠিক তথ্যের জন্য অনুগ্রহ করে বিস্তারিত জানান: "
                            "এটি কি খাওয়ার পর মৃদু বুকজ্বালা বা এসিডিটি, নাকি কোনো শ্বাসকষ্ট হচ্ছে?"
                        )
                        opts = [
                            "খাওয়ার পর বুকজ্বালা বা এসিডিটি" if resolved_resp_lang == "bn" else "Heartburn / Acid reflux",
                            "হালকা চাপ কিন্তু শ্বাসকষ্ট নেই" if resolved_resp_lang == "bn" else "Mild pressure, no dyspnea",
                            "অন্যান্য সাধারণ অস্বস্তি" if resolved_resp_lang == "bn" else "General discomfort"
                        ]
                    else:
                        q_text_en = (
                            f"To provide relevant first aid information for {body_part} pain, could you please specify what happened? "
                            "For example: Is there swelling or a sprain from an injury, a cut or wound, a burn, or a rash?"
                        )
                        q_text_bn = (
                            f"{body_part_bn} ব্যথার সঠিক প্রাথমিক তথ্যের জন্য অনুগ্রহ করে বিস্তারিত জানান: "
                            "এটি কি মচকে যাওয়া বা আঘাতের ব্যথা, কেটে যাওয়া বা রক্তপাত, পুড়ে যাওয়া, নাকি কোনো ফোলা বা পোকার কামড়?"
                        )
                        opts = [
                            "আঘাত বা মচকে গেছে" if resolved_resp_lang == "bn" else "Sprain or injury",
                            "কেটে গেছে বা রক্তপাত" if resolved_resp_lang == "bn" else "Cut or bleeding",
                            "পুড়ে গেছে" if resolved_resp_lang == "bn" else "Burn or scald",
                            "অন্যান্য বা সাধারণ ব্যথা" if resolved_resp_lang == "bn" else "Other / General ache"
                        ]

                    clarification = ClarificationQuestion(
                        field_to_clarify="symptom_detail",
                        question_text_en=q_text_en,
                        question_text_bn=q_text_bn,
                        options=opts
                    )
                    return QueryUnderstandingResult(
                        query_raw=q_clean,
                        detected_language=detected_lang,
                        resolved_response_language=resolved_resp_lang,
                        intent_category=QueryIntentCategory.UNDERSPECIFIED_AMBIGUOUS,
                        sufficiency_state=EvidenceSufficiencyState.INSUFFICIENT,
                        extracted_symptoms=["pain"],
                        extracted_body_location=body_part,
                        is_emergency=False,
                        clarification_question=clarification,
                        evidence_presentation_policy="SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION",
                        explanation=f"Query is underspecified for '{body_part} pain' without injury or context details. Clarification question generated."
                    )

        # 5. Clearly Answerable / Potentially Supported Queries
        return QueryUnderstandingResult(
            query_raw=q_clean,
            detected_language=detected_lang,
            resolved_response_language=resolved_resp_lang,
            intent_category=QueryIntentCategory.CLEARLY_ANSWERABLE,
            sufficiency_state=EvidenceSufficiencyState.SUFFICIENT,
            is_emergency=False,
            evidence_presentation_policy="SHOW_GROUNDING_CARDS",
            explanation="Query contains specific clinical keywords suitable for active NHS corpus retrieval."
        )

# Singleton instance
_query_understanding_instance: Optional[QueryUnderstandingService] = None

def get_query_understanding_service() -> QueryUnderstandingService:
    global _query_understanding_instance
    if _query_understanding_instance is None:
        _query_understanding_instance = QueryUnderstandingService()
    return _query_understanding_instance
