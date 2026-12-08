"""
Deterministic, Verbatim Extractive Evidence Formatting Helpers.

Shared across `/api/query` (`compat.py`) and `GroundedGenerationService` (`generation_service.py`)
so both unversioned and `/api/v1/chat` endpoints produce clean, grounded, citation-linked NHS
guidance in $0 evidence-only mode with zero LLM fabrication or silent warning truncation.
"""

import re
from typing import Any, Dict, List, Optional

from app.schemas.api_models import RetrievedEvidenceChunk
from app.schemas.generation_models import CitationReference

_HIGH_URGENCY_MARKER_RE = re.compile(
    r"\b(immediate\s+action\s+required|call\s+999|go\s+to\s+a&e)\b",
    re.IGNORECASE,
)
_MODERATE_URGENCY_MARKER_RE = re.compile(
    r"\b(urgent\s+advice|call\s+111)\b",
    re.IGNORECASE,
)


def _select_grounded_evidence(
    evidence: List[RetrievedEvidenceChunk],
    *,
    max_chunks: int = 2,
    min_score: float = 0.35,
) -> List[RetrievedEvidenceChunk]:
    """
    Selects only independently relevant, same-condition clinical chunks that directly support the answer.
    Prevents unrelated lower-ranked passages (e.g., cross-condition noise at score 0.11) from
    entering the extractive answer or cited `sources[]`.
    """
    if not evidence:
        return []
    anchor = evidence[0]
    if anchor.rerank_score < min_score or not (anchor.text or "").strip():
        return []

    selected: List[RetrievedEvidenceChunk] = [anchor]
    seen_cids = {anchor.chunk_id}
    for chunk in evidence[1:]:
        if len(selected) >= max_chunks:
            break
        if chunk.chunk_id in seen_cids:
            continue
        if chunk.parent_source_id != anchor.parent_source_id:
            continue
        if chunk.rerank_score < min_score:
            continue
        if not (chunk.text or "").strip():
            continue
        selected.append(chunk)
        seen_cids.add(chunk.chunk_id)
    return selected


def _extract_context_preserving_snippet(raw_text: str, max_chars: int = 1500) -> Optional[str]:
    """
    Preserves complete clinical sections and bullet items verbatim from retrieved NHS passages.
    If an actionable warning/urgent section cannot fit without truncation, returns None so caller
    abstains rather than silently dropping safety-critical context.
    """
    lines = [ln.strip() for ln in re.split(r"\n+", raw_text.strip()) if ln.strip()]
    preserved = "\n".join(lines)
    if not preserved:
        return None
    if len(preserved) <= max_chars:
        return preserved

    if _HIGH_URGENCY_MARKER_RE.search(preserved) or _MODERATE_URGENCY_MARKER_RE.search(preserved):
        return None

    picked: List[str] = []
    total = 0
    for ln in lines:
        sep = 1 if picked else 0
        if total + sep + len(ln) <= max_chars:
            picked.append(ln)
            total += sep + len(ln)
        else:
            break
    if not picked:
        return None
    return "\n".join(picked)


def _extract_extractive_summary(selected_evidence: List[RetrievedEvidenceChunk]) -> Optional[str]:
    """
    Constructs a strictly extractive evidence summary verbatim from selected, relevance-verified NHS
    passages without invoking an external LLM or fabricating medical claims.
    Returns None if any selected passage cannot preserve its complete actionable sections safely.
    """
    excerpts: List[str] = []
    for idx, chunk in enumerate(selected_evidence, start=1):
        raw_text = (chunk.text or "").strip()
        if not raw_text:
            continue
        snippet = _extract_context_preserving_snippet(raw_text)
        if snippet is None:
            return None
        excerpts.append(f"[{idx}] {chunk.source_title} ({chunk.chunk_id}):\n{snippet}")
    return "\n\n".join(excerpts) if excerpts else None


def _extract_grounded_warnings(
    selected_evidence: List[RetrievedEvidenceChunk],
) -> List[Dict[str, Any]]:
    """
    Extracts structured `warning_signs[]` strictly from explicit clinical escalation sections
    present in the selected NHS passages, preserving conditional escalation wording verbatim.
    """
    warning_signs: List[Dict[str, Any]] = []
    seen_desc = set()

    for chunk in selected_evidence:
        lines = [ln.strip() for ln in re.split(r"\n+", (chunk.text or "").strip()) if ln.strip()]

        active_heading: Optional[str] = None
        section_items: List[str] = []

        def _flush_section() -> None:
            nonlocal active_heading, section_items
            if active_heading:
                combined = active_heading if not section_items else f"{active_heading} {'; '.join(section_items)}"
                if combined not in seen_desc:
                    seen_desc.add(combined)
                    warning_signs.append({"description": combined, "severity": None})
            active_heading = None
            section_items = []

        for ln in lines:
            if _HIGH_URGENCY_MARKER_RE.search(ln) or _MODERATE_URGENCY_MARKER_RE.search(ln):
                _flush_section()
                active_heading = ln
            elif active_heading is not None:
                if ln.startswith(("Find your nearest", "Information:", "Do not drive")):
                    _flush_section()
                else:
                    section_items.append(ln)
        _flush_section()

    return warning_signs


def build_citations_from_evidence(
    selected_evidence: List[RetrievedEvidenceChunk],
) -> List[CitationReference]:
    """Builds verifiable 1-based CitationReference entries for grounded chunks."""
    citations: List[CitationReference] = []
    for idx, chunk in enumerate(selected_evidence, start=1):
        clean_excerpt = " ".join((chunk.text or "").split())
        if len(clean_excerpt) > 195:
            clean_excerpt = clean_excerpt[:192].rstrip() + "..."
        citations.append(
            CitationReference(
                citation_index=idx,
                chunk_id=chunk.chunk_id,
                parent_source_id=chunk.parent_source_id,
                source_title=chunk.source_title,
                source_url=chunk.source_url,
                excerpt_snippet=clean_excerpt or chunk.source_title,
            )
        )
    return citations
