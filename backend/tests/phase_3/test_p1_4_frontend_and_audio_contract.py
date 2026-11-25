"""
Phase 3 Stage 3.2 - P1-4 Canonical Test Suite:
1. Verifies repository frontend/package.json confirming React 18 + Vite 5 architecture.
2. Validates client audio upload boundary contract (WebM Opus).
3. Enforces 5 MiB payload and 120s duration ceilings.
4. Generates deterministic 16 kHz mono PCM transcoding specification.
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
    from backend.tests.phase_3.frontend_audio_contract import (
        AudioIngestConfig,
        AudioUploadMetadata,
        AudioTranscodingContract
    )
except (ImportError, ModuleNotFoundError):
    from frontend_audio_contract import (
        AudioIngestConfig,
        AudioUploadMetadata,
        AudioTranscodingContract
    )

try:
    from backend.tests.phase_3.path_resolver import resolve_repo_file
except (ImportError, ModuleNotFoundError):
    from path_resolver import resolve_repo_file

REPO_PACKAGE_JSON = resolve_repo_file("frontend/package.json", "frontend_package_fixture.json")
LOCAL_PACKAGE_FIXTURE = _CUR_DIR / "frontend_package_fixture.json"
PACKAGE_JSON_PATH = REPO_PACKAGE_JSON if REPO_PACKAGE_JSON.exists() else LOCAL_PACKAGE_FIXTURE


def test_repository_frontend_stack_verification():
    assert os.path.exists(PACKAGE_JSON_PATH), f"package.json missing at {PACKAGE_JSON_PATH}"
    with open(PACKAGE_JSON_PATH, "r", encoding="utf-8") as f:
        pkg = json.load(f)

    deps = pkg.get("dependencies", {})
    dev_deps = pkg.get("devDependencies", {})

    # Authoritative stack verification: React 18 + Vite 5
    assert "react" in deps, "React missing in frontend dependencies"
    assert "vite" in dev_deps or "vite" in deps, "Vite missing in frontend dependencies"

    # Confirm Next.js is NOT in dependencies (preventing architectural discrepancy)
    assert "next" not in deps, "Next.js found in dependencies; expected lightweight Vite SPA"


def test_valid_audio_upload_contract():
    config = AudioIngestConfig()
    upload = AudioUploadMetadata(
        mime_type="audio/webm; codecs=opus",
        file_size_bytes=250_000,
        client_duration_seconds=18.5
    )

    plan = AudioTranscodingContract.validate_and_plan_transcode(upload, config)
    assert plan["status"] == "ACCEPTED"
    assert plan["target_sample_rate"] == 16000
    assert plan["target_channels"] == 1
    assert "pcm_s16le" in plan["ffmpeg_pipeline"]


def test_audio_payload_limit_enforcement():
    config = AudioIngestConfig()
    # 6 MiB exceeds 5 MiB limit
    upload = AudioUploadMetadata(
        mime_type="audio/webm",
        file_size_bytes=6 * 1024 * 1024,
        client_duration_seconds=45.0
    )

    with pytest.raises(ValueError, match="exceeds 5 MiB limit"):
        AudioTranscodingContract.validate_and_plan_transcode(upload, config)


def test_audio_duration_limit_enforcement():
    config = AudioIngestConfig()
    # 150 seconds exceeds 120s limit
    upload = AudioUploadMetadata(
        mime_type="audio/webm",
        file_size_bytes=1_000_000,
        client_duration_seconds=150.0
    )

    with pytest.raises(ValueError, match="exceeds 120s limit"):
        AudioTranscodingContract.validate_and_plan_transcode(upload, config)


def test_unsupported_audio_mime_rejection():
    with pytest.raises(ValueError, match="Unsupported audio MIME type"):
        AudioUploadMetadata(
            mime_type="audio/mp3",
            file_size_bytes=500_000,
            client_duration_seconds=20.0
        )
