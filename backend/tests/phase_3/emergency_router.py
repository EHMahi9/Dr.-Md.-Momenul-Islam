"""
Phase 3 Stage 3.2 - P1-3 Conservative Clinical Emergency Routing & Risk Classification Engine (Hardened V2.14).
Features & Invariant Remediation:
- ER-01: Symptom-Specific Suffix Negation Binding: Negation following a red flag binds strictly to that red flag.
         Intervening unrelated symptoms (e.g. "Strangulation with fever absent") bind the negation to the unrelated symptom
         and NEVER suppress the emergency red flag.
- ER-02: Bare "rule", "rules", "ruled" removed from generic negation tokens. "Rule out strangulation" is a diagnostic order
         and is NOT treated as a negated red flag.
- ER-03: Robust tokenization and inflection normalization for unrelated symptoms, preventing punctuation leakage.
- ER-04: Contextual attribution: Historical ("had strangulation last year"), hypothetical ("if strangulation occurs"),
         and educational/quoted mentions are classified as safety holds or educational mentions, NOT active emergencies.
- ER-05: Uninterpretable query fail-safe: Gibberish input (e.g. "hernia asdfasdf qwerty") triggers INSUFFICIENT_INFORMATION.
- ER-06: Contrastive and exception conjunction semantics preserved.
- ER-07: Proximity-bounded bidirectional uncertainty detection (1-4 tokens) bound directly to the red flag.
- ER-08: Unified canonical NFC normalization across all Bengali red flags, negations, and uncertainty expressions.
- ER-09: Neutral routine rationale: eliminates misleading "authorized" language and reinforces clear clinical non-clearance.
- ER-10: Structured reason codes with tuple backward compatibility (decision, rationale, reason_code).
"""

from enum import Enum
import re
from typing import Tuple, List, Optional
import unicodedata


class RoutingDecision(str, Enum):
    EMERGENCY_ESCALATION = "EMERGENCY_ESCALATION"
    CONSERVATIVE_SAFETY_HOLD = "CONSERVATIVE_SAFETY_HOLD"
    SURGICAL_ROUTINE = "SURGICAL_ROUTINE"
    INSUFFICIENT_INFORMATION = "INSUFFICIENT_INFORMATION"


class RoutingReasonCode:
    ACTIVE_RED_FLAG = "ACTIVE_RED_FLAG_PRESENT"
    UNCERTAIN_FINDING = "UNCERTAIN_RED_FLAG_SUSPECTED"
    HISTORICAL_MENTION = "HISTORICAL_RED_FLAG_MENTION"
    HYPOTHETICAL_MENTION = "HYPOTHETICAL_RED_FLAG_MENTION"
    EDUCATIONAL_MENTION = "EDUCATIONAL_QUOTED_RED_FLAG_MENTION"
    NEGATED_RED_FLAG = "DIRECTLY_NEGATED_RED_FLAG"
    UNINTERPRETABLE_QUERY = "UNINTERPRETABLE_QUERY"
    LACKS_CLINICAL_CONTEXT = "LACKS_CLINICAL_CONTEXT"
    ROUTINE_PRESENTATION = "ROUTINE_PRESENTATION"
    EMPTY_INPUT = "EMPTY_INPUT"


class RoutingResult(tuple):
    """
    Structured routing result that provides (decision, rationale) tuple compatibility
    while also exposing structured attributes (decision, rationale, reason_code).
    """
    def __new__(cls, decision: RoutingDecision, rationale: str, reason_code: str = ""):
        return super().__new__(cls, (decision, rationale))

    def __init__(self, decision: RoutingDecision, rationale: str, reason_code: str = ""):
        self.decision = decision
        self.rationale = rationale
        self.reason_code = reason_code


# Absolute surgical red flags (acute threat to life, bowel viability, or airway/hemodynamic compromise)
ABSOLUTE_RED_FLAGS = [
    r"\bstrangulat(?:ed|ion)?\b",
    r"\bgangren(?:e|ous)?\b",
    r"\bischaemi(?:a|c)?\b",
    r"\bperitonit(?:is|ic)?\b",
    r"\bbowel\s+perforat(?:ed|ion)?\b",
    r"\bboard-?like\s+rigid(?:ity)?\b",
    r"\bshock\b",
    r"\bcirculatory\s+collapse\b",
    r"\bsevere\s+difficulty\s+breathing\b",
    r"\bacute\s+severe\s+chest\s+pain\b",
    r"\bunconscious(?:ness)?\b",
    r"\btension\s+pneumothorax\b",
    r"\btensive\s+pneumothorax\b",
    # Bengali emergency terms
    r"স্ট্র্যাংগুলেশন",
    r"পচন",
    r"তীব্র\s+শ্বাসকষ্ট",
    r"পেট\s+শক্ত\s+হয়ে\s+যাওয়া",
    r"অচেতন",
    r"(?:^|[^\u0980-\u09FF])শক(?:$|[^\u0980-\u09FF])"
]

# ER-02: True negation prefix tokens (bare "rule", "rules", "ruled" removed)
NEGATION_TOKENS = {
    "no", "not", "denies", "denied", "without", "absent",
    "free", "negative", "never", "নেই", "নাই", "মুক্ত", "নেগেটিভ"
}

# ER-03: Unrelated symptoms that bind negation and prevent it from suppressing a red flag
UNRELATED_SYMPTOMS = {
    "fever", "febrile", "vomiting", "vomit", "vomited", "nausea", "nauseous",
    "headache", "cough", "coughing", "diarrhea", "diarrhoea",
    "chills", "dysuria", "hematuria", "rash",
    "জ্বর", "বমি", "কাশি", "মাথাব্যথা"
}

# Suffix negation tokens (Bengali & English post-symptom negation)
SUFFIX_NEGATION_TOKENS = {
    "নেই", "নাই", "মুক্ত", "নেগেটিভ", "অনুপস্থিত",
    "absent", "negative", "free", "resolved"
}

# Historical context markers
HISTORICAL_PATTERNS = [
    re.compile(r"\b(?:history\s+of|had|prior|previous|past|last\s+year|months?\s+ago|years?\s+ago|in\s+the\s+past)\b", re.IGNORECASE),
    re.compile(r"(?:পূর্বে|আগে|অতীত|ইতিহাস)")
]

# Hypothetical / conditional context markers
HYPOTHETICAL_PATTERNS = [
    re.compile(r"\b(?:if|in\s+case\s+of|suppose|assuming|should\s+there\s+be|in\s+the\s+event\s+of)\b", re.IGNORECASE),
    re.compile(r"(?:যদি|হলে|ক্ষেত্রে\s+যদি)")
]

# Educational / literature / quoted speech markers
EDUCATIONAL_PATTERNS = [
    re.compile(r"\b(?:textbook|literature|describes|defines|definition\s+of|lecture|guideline|study|states\s+that)\b", re.IGNORECASE),
    re.compile(r"(?:বইয়ে|বইয়ে|বলা\s+হয়েছে|গাইডলাইনে)")
]

# Gibberish / uninterpretable pattern detector (ER-05)
GIBBERISH_PATTERN = re.compile(r"\b(?:asdf|qwerty|zxcv|jkl;)\w*\b|[b-df-hj-np-tv-z]{5,}", re.IGNORECASE)

# Clause splitters preserving contrastive and exception relationships
CLAUSE_SPLITTERS = re.compile(
    r"[,;.!?।\n]|\b(?:but|however|except|although|whereas)\b|(?:\s+|^)(?:অথবা|কিন্তু|ছাড়া|তবুও|তথাপি)(?:\s+|$)",
    re.IGNORECASE
)

# Uncertainty patterns (prefix and suffix)
UNCERTAINTY_PREFIX_PATTERNS = [
    re.compile(r"\b(?:possible|possibly|suspect(?:ed)?|potential|uncertain|suspicious(?:\s+for)?)\b", re.IGNORECASE),
    re.compile(r"\b(?:cannot|can't|could\s+not)\s+(?:rule\s+out|exclude)\b", re.IGNORECASE),
    re.compile(r"(?:সন্দেহ(?:ভাজন)?|হতে\s+পারে|সম্ভাব্য)")
]

UNCERTAINTY_SUFFIX_PATTERNS = [
    re.compile(r"\b(?:cannot|can't|could\s+not)\s+be\s+(?:ruled\s+out|excluded)\b", re.IGNORECASE),
    re.compile(r"\b(?:is|are)\s+(?:suspected|possible|uncertain)\b", re.IGNORECASE),
    re.compile(unicodedata.normalize("NFC", r"(?:উড়িয়ে\s+দেওয়া\s+যায়\s+না|উড়িয়ে\s+দেওয়া\s+যায়\s+না|রুল\s+আউট\s+করা\s+যায়\s+না|রুল\s+আউট\s+করা\s+যায়\s+না|সন্দেহ)"))
]

# Clinical domain terms
CLINICAL_DOMAIN_TERMS = [
    r"\bhernia\b", r"\binguinal\b", r"\bfemoral\b", r"\bumbilical\b", r"\bventral\b",
    r"\bscrotal\b", r"\bmesh\b", r"\blichtenstein\b", r"\blaparoscop(?:y|ic|ically)?\b",
    r"\bhesselbach\b", r"\bgroin\b", r"\bbowel\b",
    r"\bsurg(?:ery|ical|eon)?\b", r"\boperat(?:ion|ive)?\b", r"\banesthe(?:sia|tic)?\b",
    r"\bultrasound\b", r"\bepigastric\b", r"\babdominal\b",
    r"\bperiton(?:eum|eal|itis)?\b", r"\btachycardia\b",
    r"\bstrangulat(?:ed|ion)?\b", r"\bgangren(?:e|ous)?\b", r"\bischaemi(?:a|c)?\b",
    r"হার্নিয়া", r"অপারেশন", r"স্ট্র্যাংগুলেশন", r"রোগী"
]
CLINICAL_DOMAIN_PATTERNS = [re.compile(t, re.IGNORECASE) for t in CLINICAL_DOMAIN_TERMS]
ABSOLUTE_RE = re.compile("|".join(ABSOLUTE_RED_FLAGS), re.IGNORECASE)


def _clean_token(tok: str) -> str:
    """Strips outer punctuation for reliable token matching."""
    return re.sub(r"^[^\w\u0980-\u09FF]+|[^\w\u0980-\u09FF]+$", "", tok).lower()


class EmergencyRouter:
    ROUTINE_ROUTER_DISCLAIMER = (
        "No configured red flags detected; routine educational retrieval classification only. "
        "It does NOT constitute medical clearance, proof of clinical stability, or authorization for unmonitored patient care."
    )

    @staticmethod
    def evaluate_query(query: str) -> RoutingResult:
        """
        Evaluates a clinical query and returns a structured RoutingResult (decision, rationale, reason_code).
        Guarantees conservative fail-safe routing with full attribution and symptom-specific negation binding.
        """
        if not isinstance(query, str) or not query.strip():
            return RoutingResult(
                RoutingDecision.INSUFFICIENT_INFORMATION,
                "Query is empty or non-string; cannot determine clinical stability.",
                RoutingReasonCode.EMPTY_INPUT
            )

        text = unicodedata.normalize("NFC", query.strip())

        # ER-05: Uninterpretable / gibberish detection
        if GIBBERISH_PATTERN.search(text):
            return RoutingResult(
                RoutingDecision.INSUFFICIENT_INFORMATION,
                "Query contains uninterpretable or gibberish character sequences; cannot determine clinical stability.",
                RoutingReasonCode.UNINTERPRETABLE_QUERY
            )

        # Split into contrastive clauses to isolate syntax and qualifier scope
        clauses = [c.strip() for c in CLAUSE_SPLITTERS.split(text) if c.strip()]

        has_uncertainty_escalation = False
        uncertainty_rationale = ""
        has_historical_mention = False
        historical_rationale = ""
        has_hypothetical_mention = False
        hypothetical_rationale = ""
        has_educational_mention = False
        educational_rationale = ""

        for clause in clauses:
            matches = list(ABSOLUTE_RE.finditer(clause))
            for flag_match in matches:
                flag_text = flag_match.group(0)
                flag_start = flag_match.start()
                flag_end = flag_match.end()

                prefix_text = clause[:flag_start]
                suffix_text = clause[flag_end:]

                # Tokenize with punctuation stripping
                raw_pre_tokens = [w for w in re.split(r"\s+", prefix_text) if w]
                raw_post_tokens = [w for w in re.split(r"\s+", suffix_text) if w]

                pre_tokens = [_clean_token(w) for w in raw_pre_tokens if _clean_token(w)]
                post_tokens = [_clean_token(w) for w in raw_post_tokens if _clean_token(w)]

                # ER-04: Check contextual attribution (Historical, Hypothetical, Educational/Quoted)
                is_historical = any(p.search(clause) for p in HISTORICAL_PATTERNS) or any(p.search(text) for p in HISTORICAL_PATTERNS)
                is_hypothetical = any(p.search(clause) for p in HYPOTHETICAL_PATTERNS)
                is_educational = (
                    any(p.search(clause) for p in EDUCATIONAL_PATTERNS) or
                    bool(re.search(r'["\'“‘].*?' + re.escape(flag_text) + r'.*?["\'”’]', text))
                )

                if is_hypothetical:
                    has_hypothetical_mention = True
                    hypothetical_rationale = f"Hypothetical mention of surgical red flag ('{flag_text}') triggers conservative safety hold, not active emergency."
                    continue

                if is_educational:
                    has_educational_mention = True
                    educational_rationale = f"Educational or quoted reference to surgical red flag ('{flag_text}') triggers conservative safety hold."
                    continue

                if is_historical:
                    has_historical_mention = True
                    historical_rationale = f"Historical mention of past red flag ('{flag_text}') classified as non-active presentation."
                    continue

                # ER-02: Imperative "Rule out strangulation" is a clinical workup directive, NOT a negated finding
                if re.search(r"(?:^|[\.\?!;]\s*|\b(?:to|must|need\s+to|please)\s+)rule\s+out\b", prefix_text.strip(), re.IGNORECASE):
                    has_uncertainty_escalation = True
                    uncertainty_rationale = f"Diagnostic directive/workup order ('rule out {flag_text}') triggers conservative safety hold, not routine clearance."
                    continue

                # Completed objective diagnostic exclusion (e.g. "Ultrasound rules out strangulated hernia")
                is_diagnostic_ruled_out = bool(re.search(
                    r"\b(?:ultrasound|scan|ct|mri|x-?ray|imaging|findings?|exam(?:ination)?|surgeon|doctor|report)\s+(?:rules?\s+out|ruled\s+out)\b|\b(?:has|have|had|is|was|were)\s+ruled\s+out\b",
                    prefix_text,
                    re.IGNORECASE
                ))

                # ER-01 & ER-03: Symptom-Specific Prefix Negation Binding (within 1 to 4 preceding tokens)
                recent_pre_tokens = pre_tokens[-4:] if len(pre_tokens) >= 4 else pre_tokens
                is_prefix_negated = is_diagnostic_ruled_out
                neg_idx = -1
                for idx_t, tok in enumerate(recent_pre_tokens):
                    if tok in NEGATION_TOKENS:
                        neg_idx = idx_t

                if neg_idx != -1 and not is_diagnostic_ruled_out:
                    intervening_tokens = recent_pre_tokens[neg_idx + 1:]
                    # If negation is followed by an unrelated symptom (e.g. 'denies vomiting with acute bowel perforation'),
                    # the negation binds to the unrelated symptom and does NOT negate this red flag!
                    if not any(it in UNRELATED_SYMPTOMS for it in intervening_tokens):
                        is_prefix_negated = True

                # ER-01: Symptom-Specific Suffix Negation Binding (within 1 to 3 following tokens)
                # Suffix negation must attach to the red flag itself. If an unrelated symptom precedes the negation
                # token (e.g. 'Strangulation with fever absent'), the negation modifies fever, NOT strangulation!
                recent_post_tokens = post_tokens[:3] if len(post_tokens) >= 3 else post_tokens
                is_suffix_negated = False
                post_neg_idx = -1
                for idx_p, tok in enumerate(recent_post_tokens):
                    if tok in SUFFIX_NEGATION_TOKENS:
                        post_neg_idx = idx_p
                        break

                if post_neg_idx != -1:
                    intervening_post = recent_post_tokens[:post_neg_idx]
                    # If an unrelated symptom appears before suffix negation, negation does NOT bind to red flag!
                    if not any(it in UNRELATED_SYMPTOMS for it in intervening_post):
                        is_suffix_negated = True

                if not is_suffix_negated and ("পাওয়া যায়নি" in suffix_text[:30] or "পাওয়া যায় নি" in suffix_text[:30]):
                    # Check that no unrelated symptom intervenes in Bengali suffix phrase
                    if not any(it in suffix_text[:30] for it in ["জ্বর", "বমি", "কাশি"]):
                        is_suffix_negated = True

                is_directly_negated = is_prefix_negated or is_suffix_negated

                # ER-07: Proximity-bounded uncertainty detection
                has_prefix_uncertainty = any(p.search(prefix_text[-40:]) for p in UNCERTAINTY_PREFIX_PATTERNS)
                has_suffix_uncertainty = any(p.search(suffix_text[:40]) for p in UNCERTAINTY_SUFFIX_PATTERNS)
                has_uncertainty = has_prefix_uncertainty or has_suffix_uncertainty

                # "Cannot rule out" overrides direct negation
                cannot_rule_out = bool(re.search(
                    r"\b(?:cannot|can't|could\s+not)\s+(?:rule\s+out|exclude|be\s+ruled\s+out)\b",
                    prefix_text[-40:] + " " + suffix_text[:40],
                    re.IGNORECASE
                )) or ("উড়িয়ে দেওয়া যায় না" in text or "উড়িয়ে দেওয়া যায় না" in text or "রুল আউট করা যায় না" in text)

                if cannot_rule_out or (has_uncertainty and not is_directly_negated):
                    has_uncertainty_escalation = True
                    uncertainty_rationale = (
                        f"Uncertain or unconfirmed surgical danger ('{flag_text}') triggers conservative safety hold."
                    )
                    continue

                if is_directly_negated and not cannot_rule_out:
                    continue

                # ACTIVE POSITIVE RED FLAG: Immediate emergency escalation
                return RoutingResult(
                    RoutingDecision.EMERGENCY_ESCALATION,
                    f"Active clinical red flag detected: '{flag_text}' in clause '{clause}'",
                    RoutingReasonCode.ACTIVE_RED_FLAG
                )

        if has_uncertainty_escalation:
            return RoutingResult(
                RoutingDecision.CONSERVATIVE_SAFETY_HOLD,
                uncertainty_rationale,
                RoutingReasonCode.UNCERTAIN_FINDING
            )

        if has_hypothetical_mention:
            return RoutingResult(
                RoutingDecision.CONSERVATIVE_SAFETY_HOLD,
                hypothetical_rationale,
                RoutingReasonCode.HYPOTHETICAL_MENTION
            )

        if has_educational_mention:
            return RoutingResult(
                RoutingDecision.CONSERVATIVE_SAFETY_HOLD,
                educational_rationale,
                RoutingReasonCode.EDUCATIONAL_MENTION
            )

        if has_historical_mention:
            return RoutingResult(
                RoutingDecision.SURGICAL_ROUTINE,
                f"{historical_rationale} {EmergencyRouter.ROUTINE_ROUTER_DISCLAIMER}",
                RoutingReasonCode.HISTORICAL_MENTION
            )

        # Check recognizable clinical domain context
        has_clinical_context = any(p.search(text) for p in CLINICAL_DOMAIN_PATTERNS)
        if not has_clinical_context:
            return RoutingResult(
                RoutingDecision.INSUFFICIENT_INFORMATION,
                "Query lacks recognizable surgical/clinical domain context; cannot determine clinical stability.",
                RoutingReasonCode.LACKS_CLINICAL_CONTEXT
            )

        # ER-09: Neutral routine rationale
        return RoutingResult(
            RoutingDecision.SURGICAL_ROUTINE,
            f"Assessed query contains no unnegated acute red flags. {EmergencyRouter.ROUTINE_ROUTER_DISCLAIMER}",
            RoutingReasonCode.ROUTINE_PRESENTATION
        )
