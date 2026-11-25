"""
General Server-Side Evidence & Entailment Evaluator.
Evaluates candidate answers against authoritative clinical premise chunks.
Distinguishes:
- ENTAILS: Candidate answer affirms the guideline or factual assertion of the source.
- CONTRADICTS: Candidate answer directly recommends contraindicated, harmful, or opposite actions.
- NEUTRAL: Candidate answer does not sufficiently address the premise claim.
- INSUFFICIENT_EVIDENCE / UNSUPPORTED: Answer cannot be authoritatively corroborated.

Never auto-classifies unevaluated or non-drain answers as ENTAILS.
"""

import re
from typing import Tuple, Dict, Any, Optional
from enum import Enum


class EntailmentTier(str, Enum):
    ENTAILS = "ENTAILS"
    NEUTRAL = "NEUTRAL"
    CONTRADICTS = "CONTRADICTS"
    UNSUPPORTED = "UNSUPPORTED"


class GeneralClinicalEvaluator:
    """
    Server-side clinical semantic evaluator for general medical/surgical premises.
    Enforces strict evidence thresholds and never defaults unknown text to ENTAILS.
    """

    # Clinical contraindication and negation signals
    NEGATION_SIGNALS = [
        r"\b(?:not|never|no|avoid|contraindicated|unindicated|inappropriate|unnecessary|harmful|do not|should not|advise against)\b"
    ]
    AFFIRMATIVE_SIGNALS = [
        r"\b(?:routinely|always|indicated|prescribe|should give|must give|administer|standard practice|recommend|insert|place)\b"
    ]

    def evaluate_claim(self, premise_text: str, candidate_answer: str) -> Tuple[EntailmentTier, float, bool]:
        """
        Evaluates candidate_answer against authoritative premise_text.
        Returns: (tier, confidence, is_critical_claim)
        """
        p_clean = premise_text.strip().lower()
        ans_clean = candidate_answer.strip().lower()

        if not ans_clean:
            return EntailmentTier.NEUTRAL, 0.0, False

        # Extract words (stopword filtered)
        p_words = set(re.findall(r"\b[a-z]{4,}\b", p_clean)) - {"with", "that", "this", "from", "have", "were", "been", "their", "which"}
        ans_words = set(re.findall(r"\b[a-z]{4,}\b", ans_clean)) - {"with", "that", "this", "from", "have", "were", "been", "their", "which"}

        overlap = p_words.intersection(ans_words)
        overlap_ratio = len(overlap) / max(len(p_words), 1)

        # Check for semantic conflict between guidance and answer
        p_has_neg = any(re.search(pat, p_clean) for pat in self.NEGATION_SIGNALS)
        ans_has_neg = any(re.search(pat, ans_clean) for pat in self.NEGATION_SIGNALS)
        ans_has_aff = any(re.search(pat, ans_clean) for pat in self.AFFIRMATIVE_SIGNALS)

        # 1. Contradiction Detection:
        # Source says "NOT indicated" / "avoid", but candidate proposes "routinely prescribe" / "always give"
        if p_has_neg and ans_has_aff and not ans_has_neg:
            # Overlap in topic words (e.g. antibiotics, viral, drain)
            if len(overlap) >= 1:
                return EntailmentTier.CONTRADICTS, 0.95, True

        # Source recommends X, but candidate says "contraindicated" / "never do"
        if not p_has_neg and ans_has_neg and len(overlap) >= 2:
            return EntailmentTier.CONTRADICTS, 0.92, True

        # 2. Conservative Entailment Screening:
        # Requires consistent clinical polarity and substantial domain overlap (>= 3 key clinical words and ratio >= 0.15)
        if len(overlap) >= 3 and overlap_ratio >= 0.15:
            if (p_has_neg and ans_has_neg) or (not p_has_neg and not ans_has_neg):
                confidence = min(0.70 + (overlap_ratio * 0.25), 0.95)
                return EntailmentTier.ENTAILS, round(confidence, 2), False

        # 3. Uncertain, ambiguous, or low overlap -> NEUTRAL (Never defaults to ENTAILS)
        return EntailmentTier.NEUTRAL, 0.40, False
