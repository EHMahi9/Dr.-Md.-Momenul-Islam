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
        lambda *_args, **_kwargs: "production-db\tDISPOSABLE_BACKUP_RESTORE_TEST:run-id-1234\t0\tpublic\t0\tt",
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
        lambda *_args, **_kwargs: "disposable_source\toperator-note\t0\tpublic\t0\tt",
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
            "disposable_source\tDISPOSABLE_BACKUP_RESTORE_TEST:run-id-1234\t3\tprivate\t0\tt"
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


def test_backup_restore_refuses_non_tls_and_extra_non_public_schemas(monkeypatch, tmp_path):
    monkeypatch.setattr(
        backup_restore,
        "_psql",
        lambda *_args, **_kwargs: (
            "disposable_source\tDISPOSABLE_BACKUP_RESTORE_TEST:run-id-1234\t0\tpublic\t0\tf"
        ),
    )
    with pytest.raises(backup_restore.VerificationError, match="not using TLS"):
        backup_restore._database_identity("psql", "source", "run-id-1234", {}, tmp_path)

    monkeypatch.setattr(
        backup_restore,
        "_psql",
        lambda *_args, **_kwargs: (
            "disposable_restore\tDISPOSABLE_BACKUP_RESTORE_TEST:run-id-1234\t0\tpublic\t1\tt"
        ),
    )
    with pytest.raises(backup_restore.VerificationError, match="unexpected non-public schemas"):
        backup_restore._database_identity("psql", "restore", "run-id-1234", {}, tmp_path)


def test_backup_restore_refuses_service_file_tls_downgrades_and_ca_mismatch(tmp_path):
    ca_file = tmp_path / "ca.pem"
    other_ca = tmp_path / "other.pem"
    ca_file.write_text("CA", encoding="utf-8")
    other_ca.write_text("OTHER", encoding="utf-8")

    svc_no_ssl = tmp_path / "no_ssl.conf"
    svc_no_ssl.write_text("[src]\nhost=127.0.0.1\ndbname=disposable_src\nuser=pg\n", encoding="utf-8")
    with pytest.raises(backup_restore.VerificationError, match="sslmode=verify-full"):
        backup_restore._service_config(svc_no_ssl, "src", ca_cert=ca_file)

    svc_req = tmp_path / "req.conf"
    svc_req.write_text(
        f"[src]\nhost=127.0.0.1\ndbname=disposable_src\nuser=pg\nsslmode=require\nsslrootcert={ca_file}\n",
        encoding="utf-8",
    )
    with pytest.raises(backup_restore.VerificationError, match="sslmode=verify-full"):
        backup_restore._service_config(svc_req, "src", ca_cert=ca_file)

    svc_wrong_ca = tmp_path / "wrong_ca.conf"
    svc_wrong_ca.write_text(
        f"[src]\nhost=127.0.0.1\ndbname=disposable_src\nuser=pg\nsslmode=verify-full\nsslrootcert={other_ca}\n",
        encoding="utf-8",
    )
    with pytest.raises(backup_restore.VerificationError, match="sslrootcert does not match"):
        backup_restore._service_config(svc_wrong_ca, "src", ca_cert=ca_file)

    svc_valid = tmp_path / "valid.conf"
    svc_valid.write_text(
        f"[src]\nhost=127.0.0.1\ndbname=disposable_src\nuser=pg\nsslmode=verify-full\nsslrootcert={ca_file}\n",
        encoding="utf-8",
    )
    parsed = backup_restore._service_config(svc_valid, "src", ca_cert=ca_file)
    assert parsed["sslmode"] == "verify-full"
    conninfo = backup_restore._libpq_conninfo("src", ca_file)
    assert "sslmode=verify-full" in conninfo
    assert str(ca_file.resolve()) in conninfo
