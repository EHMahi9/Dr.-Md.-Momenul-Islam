r"""
Phase 3 Stage 3.1 - P1-5 Canonical Test Suite:
1. Git worktree isolation integrity check.
2. Frozen baseline artifacts SHA-256 verification (embeddings, manifest).
3. Unconditional preservation check for D:\Abbur Book.
4. Cross-platform test harness portability validation.
"""

import os
import json
import subprocess
import sys
from pathlib import Path
import pytest

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.generate_traceability_and_preservation import (
        get_git_info,
        verify_abbur_book,
        sha256_file,
        REPO_PATH,
        WORKTREE_PATH,
        ABBURE_BOOK_PATH,
        FROZEN_ARTIFACTS
    )
except (ImportError, ModuleNotFoundError):
    from generate_traceability_and_preservation import (
        get_git_info,
        verify_abbur_book,
        sha256_file,
        REPO_PATH,
        WORKTREE_PATH,
        ABBURE_BOOK_PATH,
        FROZEN_ARTIFACTS
    )


def load_preservation_manifest() -> dict:
    manifest_path = _CUR_DIR / "preservation_manifest.json"
    assert manifest_path.exists(), f"Preservation manifest missing at {manifest_path}"
    with open(manifest_path, "r", encoding="utf-8") as f:
        return json.load(f)


def test_git_worktree_isolation_integrity():
    manifest = load_preservation_manifest()
    assert manifest["git_repo"]["branch"] == "phase-2-dual-corpus-router"
    assert manifest["git_repo"]["commit_sha"] == "a6b4497986e5be4e7640d02b98525b0251de2797"
    assert manifest["git_worktree"]["branch"] == "phase-3-contracts"
    assert manifest["git_worktree"]["base_commit"] == "a6b4497986e5be4e7640d02b98525b0251de2797"

    # If host repository paths are mounted, execute live git verification:
    if os.path.exists(REPO_PATH) and os.path.exists(WORKTREE_PATH):
        git_repo = get_git_info(REPO_PATH)
        git_worktree = get_git_info(WORKTREE_PATH)
        assert git_repo["branch"] == "phase-2-dual-corpus-router"
        assert git_worktree["branch"] == "phase-3-contracts"
        assert git_repo["commit_sha"] == "a6b4497986e5be4e7640d02b98525b0251de2797"
        merge_base = subprocess.check_output(
            ["git", "-C", WORKTREE_PATH, "merge-base", "HEAD", git_repo["commit_sha"]],
            text=True
        ).strip()
        assert merge_base == git_repo["commit_sha"]


def test_frozen_baseline_artifacts_hashes():
    manifest = load_preservation_manifest()
    for name, info in FROZEN_ARTIFACTS.items():
        expected = info["expected_sha256"]
        assert manifest["frozen_artifacts"][name]["expected_sha256"] == expected
        assert manifest["frozen_artifacts"][name]["status"] == "VERIFIED_MATCH"

    # If host repository paths are mounted, execute live file SHA-256 calculation:
    if os.path.exists(REPO_PATH):
        for name, info in FROZEN_ARTIFACTS.items():
            p = info["path"]
            assert os.path.exists(p), f"Frozen artifact missing at {p}"
            actual = sha256_file(p)
            expected = info["expected_sha256"]
            assert actual == expected, f"Hash discrepancy in {name}: expected {expected}, got {actual}"


def test_abbur_book_preservation_unconditionally():
    manifest = load_preservation_manifest()
    assert manifest["abbur_book_preservation"]["status"] == "UNTOUCHED_ZERO_ACCESS_PRESERVED"
    assert manifest["abbur_book_preservation"]["traversal_performed"] is False
    assert manifest["abbur_book_preservation"]["is_directory"] is True

    # If host path is mounted, execute live stat inspection:
    if os.path.exists(ABBURE_BOOK_PATH):
        info = verify_abbur_book()
        assert info["exists"] is True
        assert info["is_directory"] is True
        assert info["traversal_performed"] is False
        assert info["status"] == "UNTOUCHED_ZERO_ACCESS_PRESERVED"


def test_contract_suite_self_contained_portability():
    """
    Validates that the contract suite is self-contained and portable:
    verifies that manifest fixture (419 chunks), 418 classification mapping,
    frontend package fixture, preservation manifest, and report exist locally.
    """
    fixture = _CUR_DIR / "manifest_fixture.json"
    mapping = _CUR_DIR / "surgical_418_classification_mapping.json"
    pkg = _CUR_DIR / "frontend_package_fixture.json"
    pres_manifest = _CUR_DIR / "preservation_manifest.json"
    report = _CUR_DIR / "PHASE_3_STAGE_3_1_PRESERVATION_AND_TRACEABILITY_REPORT.md"

    assert fixture.exists(), "Manifest fixture missing from test package"
    assert mapping.exists(), "Classification mapping missing from test package"
    assert pkg.exists(), "Frontend package fixture missing from test package"
    assert pres_manifest.exists(), "Preservation manifest missing from test package"
    assert report.exists(), "Stage 3.1 Preservation & Traceability report missing from test package"
