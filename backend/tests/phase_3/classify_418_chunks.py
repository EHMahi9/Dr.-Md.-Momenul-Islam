"""
Phase 3 Stage 3.2 - P0-4 Authoritative Topic Classifier & Reproducibility Generator.
Classifies the authoritative surgical corpus manifest (or bundled manifest fixture) into
priority-ranked mutually exclusive clinical categories for inguinal hernia and abdominal wall surgery.
Outputs: surgical_418_classification_mapping.json
"""

import json
import hashlib
import re
import os
import sys
from pathlib import Path
from typing import Dict, List, Any, Optional

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.path_resolver import resolve_repo_file
except (ImportError, ModuleNotFoundError):
    from path_resolver import resolve_repo_file

REPO_MANIFEST = resolve_repo_file("backend/app/data/dr_momenul_surgical_corpus_manifest.json", "manifest_fixture.json")
LOCAL_FIXTURE = _CUR_DIR / "manifest_fixture.json"

MANIFEST_PATH = str(REPO_MANIFEST if REPO_MANIFEST.exists() else LOCAL_FIXTURE)
OUTPUT_JSON = str(_CUR_DIR / "surgical_418_classification_mapping.json")

CATEGORIES = [
    "ACUTE_EMERGENCY_STRANGULATION",
    "MESH_SCIENCE_BIOMATERIALS",
    "ABDOMINAL_WALL_DIFFERENTIAL",
    "CORE_INGUINAL_HERNIA",
    "ABDOMINAL_WALL_ANATOMY_ACCESS"
]

HERNIA_QUERY = re.compile(
    r"\b(inguinal\s*hernia|hernia|inguinal\s*canal|hesselbach|deep\s*ring|"
    r"superficial\s*ring|conjoint\s*tendon|direct\s*hernia|indirect\s*hernia|"
    r"lichtenstein|mesh|herniorrhaphy|hernioplasty|herniotomy)\b",
    re.IGNORECASE
)


def compute_manifest_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().upper()


def classify_chunk(text: str, source: str) -> str:
    combined = (text + " " + source).lower()
    # Priority 1: Acute Emergency Strangulation
    if re.search(r"\b(strangulat|gangren|ischaem|irreducib|incarcerat|obstruct.*hernia)\b", combined):
        return "ACUTE_EMERGENCY_STRANGULATION"
    # Priority 2: Mesh Science & Biomaterials
    if re.search(r"\b(mesh|polypropylene|composite\s*mesh|biomaterial|prosthetic|tack|fixation)\b", combined) and not re.search(r"\b(direct|indirect|inguinal\s*canal|hesselbach)\b", combined):
        return "MESH_SCIENCE_BIOMATERIALS"
    # Priority 3: Abdominal Wall Differential
    if re.search(r"\b(femoral\s*hernia|incisional\s*hernia|umbilical\s*hernia|ventral\s*hernia|epigastric\s*hernia|obturator|spigelian|scar\s*lump|endometriosis)\b", combined):
        return "ABDOMINAL_WALL_DIFFERENTIAL"
    # Priority 4: Core Inguinal Hernia
    if re.search(r"\b(inguinal\s*hernia|inguinal\s*canal|hesselbach|deep\s*ring|superficial\s*ring|conjoint|direct\s*hernia|indirect\s*hernia|lichtenstein|herniorrhaphy|hernioplasty|herniotomy)\b", combined):
        return "CORE_INGUINAL_HERNIA"
    # Priority 5: Abdominal Wall Anatomy & Surgical Access
    return "ABDOMINAL_WALL_ANATOMY_ACCESS"


def run_classification(manifest_source_path: Optional[str] = None) -> Dict[str, Any]:
    target_path = manifest_source_path or MANIFEST_PATH
    with open(target_path, "r", encoding="utf-8") as f:
        chunks = json.load(f)

    manifest_hash = compute_manifest_sha256(target_path)
    total_manifest_chunks = len(chunks)

    category_buckets: Dict[str, List[Dict[str, Any]]] = {cat: [] for cat in CATEGORIES}
    id_to_category: Dict[str, str] = {}

    for idx, c in enumerate(chunks):
        combined = (c.get("text", "") or "") + " " + (c.get("source_title", "") or "")
        if HERNIA_QUERY.search(combined):
            chunk_idx = c.get("chunk_index", idx)
            runtime_id = f"RUN-SURG-{chunk_idx:05d}"
            cat = classify_chunk(c.get("text", "") or "", c.get("source_title", "") or "")
            id_to_category[runtime_id] = cat
            category_buckets[cat].append({
                "runtime_id": runtime_id,
                "manifest_index": chunk_idx,
                "legacy_id": c.get("chunk_id", f"LEGACY-{idx}"),
                "source_title": c.get("source_title", ""),
                "section": c.get("section_heading", ""),
                "text_snippet": (c.get("text", "") or "")[:120].strip()
            })

    counts = {cat: len(items) for cat, items in category_buckets.items()}
    total_classified = sum(counts.values())

    result = {
        "metadata": {
            "manifest_path": target_path,
            "manifest_sha256": manifest_hash,
            "expected_manifest_sha256": "8A886B18366C91110A860D9C8C75E5F88CDBFE6DBB3F2F03EE6E75F643EC8C72",
            "total_manifest_chunks": total_manifest_chunks,
            "total_classified_chunks": total_classified,
            "classifier_version": "2.4.0",
            "category_counts": counts
        },
        "id_to_category_mapping": id_to_category,
        "categories": category_buckets
    }

    return result
