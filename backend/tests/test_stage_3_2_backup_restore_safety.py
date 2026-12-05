"""Safety gates for the disposable-only backup/restore verification script."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCRIPT_PATH = BACKEND_DIR / "scripts" / "verify_postgres_backup_restore.py"
spec = importlib.util.spec_from_file_location("backup_restore_verifier", SCRIPT_PATH)
assert spec is not None and spec.loader is not None
backup_restore = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = backup_restore
spec.loader.exec_module(backup_restore)


def test_backup_restore_refuses_unmarked_or_non_disposable_databases(monkeypatch, tmp_path):
    monkeypatch.setattr(
        backup_restore,
        "_psql",
        lambda *_args, **_kwargs: "production-db\tDISPOSABLE_BACKUP_RESTORE_TEST:run-id-1234\t0\tpublic",
    )
    with pytest.raises(backup_restore.VerificationError, match="not positively marked disposable"):
        backup_restore._database_identity(
            "psql",
            "source",
            "run-id-1234",
            {},
            tmp_path,
        )


def test_backup_restore_refuses_unknown_marker_even_for_disposable_name(monkeypatch, tmp_path):
    monkeypatch.setattr(
        backup_restore,
        "_psql",
        lambda *_args, **_kwargs: "disposable_source\toperator-note\t0\tpublic",
    )
    with pytest.raises(backup_restore.VerificationError, match="not positively marked disposable"):
        backup_restore._database_identity(
            "psql",
            "source",
            "run-id-1234",
            {},
            tmp_path,
        )


def test_backup_restore_refuses_non_public_schema(monkeypatch, tmp_path):
    monkeypatch.setattr(
        backup_restore,
        "_psql",
        lambda *_args, **_kwargs: (
            "disposable_source\tDISPOSABLE_BACKUP_RESTORE_TEST:run-id-1234\t3\tprivate"
        ),
    )
    with pytest.raises(backup_restore.VerificationError, match="managed application schema must be public"):
        backup_restore._database_identity(
            "psql",
            "source",
            "run-id-1234",
            {},
            tmp_path,
        )
