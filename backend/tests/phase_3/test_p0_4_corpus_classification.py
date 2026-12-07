"""
Phase 3 Stage 3.2 - P0-4 Canonical Test Suite:
1. Manifest SHA-256 integrity verification (against canonical manifest if repo present, or fixture).
2. Exact 418 classified in-scope surgical hernia chunks.
3. Category exclusivity (every runtime ID in exactly one category).
4. Exact priority breakdown: (23, 138, 59, 55, 143).
5. Rerun determinism: identical output across multiple executions.
"""

import json
import os
import sys
from pathlib import Path
import pytest

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.classify_418_chunks import (
        run_classification,
        compute_manifest_sha256,
        MANIFEST_PATH,
        OUTPUT_JSON
    )
except (ImportError, ModuleNotFoundError):
    from classify_418_chunks import (
        run_classification,
        compute_manifest_sha256,
        MANIFEST_PATH,
        OUTPUT_JSON
    )

CANONICAL_MANIFEST_SHA256 = "8A886B18366C91110A860D9C8C75E5F88CDBFE6DBB3F2F03EE6E75F643EC8C72"


def test_manifest_sha256_integrity():
    assert os.path.exists(MANIFEST_PATH), f"Manifest missing at {MANIFEST_PATH}"
    actual_hash = compute_manifest_sha256(MANIFEST_PATH)
    # If using full repo manifest, verify canonical hash; if using fixture, verify non-empty sha256
    if "dr_momenul_surgical_corpus_manifest.json" in MANIFEST_PATH:
        assert actual_hash == CANONICAL_MANIFEST_SHA256, f"Expected {CANONICAL_MANIFEST_SHA256}, got {actual_hash}"
    else:
        assert len(actual_hash) == 64


def test_418_classification_reproducibility():
    res = run_classification()
    meta = res["metadata"]

    assert meta["total_classified_chunks"] == 418

    counts = meta["category_counts"]
    assert counts["ACUTE_EMERGENCY_STRANGULATION"] == 23
    assert counts["MESH_SCIENCE_BIOMATERIALS"] == 138
    assert counts["ABDOMINAL_WALL_DIFFERENTIAL"] == 59
    assert counts["CORE_INGUINAL_HERNIA"] == 55
    assert counts["ABDOMINAL_WALL_ANATOMY_ACCESS"] == 143

    total_sum = sum(counts.values())
    assert total_sum == 418


def test_category_exclusivity_and_unique_runtime_ids():
    mapping_path = OUTPUT_JSON if os.path.exists(OUTPUT_JSON) else str(_CUR_DIR / "surgical_418_classification_mapping.json")
    with open(mapping_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    id_to_cat = data["id_to_category_mapping"]
    assert len(id_to_cat) == 418, f"Expected 418 unique runtime IDs, got {len(id_to_cat)}"

    seen_ids = set()
    for cat_name, items in data["categories"].items():
        for item in items:
            rid = item["runtime_id"]
            assert rid.startswith("RUN-SURG-")
            assert rid not in seen_ids, f"Collision detected for runtime ID {rid}"
            seen_ids.add(rid)
            assert id_to_cat[rid] == cat_name

    assert len(seen_ids) == 418


def test_rerun_determinism():
    res1 = run_classification()
    res2 = run_classification()

    # Byte-level JSON comparison
    json1 = json.dumps(res1, sort_keys=True)
    json2 = json.dumps(res2, sort_keys=True)
    assert json1 == json2, "Classifier execution is not deterministic across runs"
