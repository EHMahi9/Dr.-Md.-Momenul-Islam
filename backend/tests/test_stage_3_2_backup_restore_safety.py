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
    assert parsed.host == "127.0.0.1"
    assert parsed.port == 5432
    assert parsed.dbname == "disposable_src"
    assert parsed.ca_cert == ca_file.resolve()
    conninfo = backup_restore._libpq_conninfo(parsed)
    assert "sslmode=verify-full" in conninfo
    assert "gssencmode=disable" in conninfo
    assert "service=" not in conninfo
    assert str(ca_file.resolve()) in conninfo

    child_env = backup_restore._endpoint_env(
        {
            "PGSERVICE": "src",
            "PGSERVICEFILE": str(svc_valid),
            "PGHOSTADDR": "10.99.99.99",
            "PGHOST": "evil.example",
            "PGPORT": "6543",
            "PGDATABASE": "prod",
            "PGUSER": "other",
            "PGTARGETSESSIONATTRS": "any",
            "PGLOADBALANCEHOSTS": "random",
            "PATH": "/usr/bin",
        },
        parsed,
    )
    for stripped_key in (
        "PGSERVICE",
        "PGSERVICEFILE",
        "PGHOSTADDR",
        "PGHOST",
        "PGPORT",
        "PGDATABASE",
        "PGUSER",
        "PGTARGETSESSIONATTRS",
        "PGLOADBALANCEHOSTS",
    ):
        assert stripped_key not in child_env
    assert child_env["PGSSLMODE"] == "verify-full"
    assert child_env["PGGSSENCMODE"] == "disable"


def test_backup_restore_refuses_inherited_pghostaddr_and_routing_env_overrides(monkeypatch, tmp_path):
    from types import SimpleNamespace

    ca_file = tmp_path / "ca.pem"
    ca_file.write_text("CA", encoding="utf-8")
    svc_file = tmp_path / "svc.conf"
    svc_file.write_text(
        f"[src]\nhost=127.0.0.1\nport=5432\ndbname=disposable_src\nuser=pg\nsslmode=verify-full\nsslrootcert={ca_file}\n"
        f"[dst]\nhost=127.0.0.1\nport=5432\ndbname=disposable_dst\nuser=pg\nsslmode=verify-full\nsslrootcert={ca_file}\n",
        encoding="utf-8",
    )
    args = SimpleNamespace(
        run_id="rc-env-check-20261207",
        pg_service_file=svc_file,
        source_service="src",
        restore_service="dst",
        ca_cert=ca_file,
        encryptor=None,
        decryptor=None,
        storage_upload_wrapper=None,
        storage_download_wrapper=None,
    )
    for key, val in (
        ("PGHOSTADDR", "127.0.0.2"),
        ("PGTARGETSESSIONATTRS", "read-write"),
        ("PGLOADBALANCEHOSTS", "random"),
        ("PGSERVICEFILE", str(svc_file)),
    ):
        monkeypatch.setenv("PGSSLMODE", "verify-full")
        monkeypatch.setenv(key, val)
        with pytest.raises(backup_restore.VerificationError, match=key):
            backup_restore._verify_arguments(args)
        monkeypatch.delenv(key, raising=False)


def test_backup_restore_rejects_routing_overrides_multihost_and_gss_encryption(tmp_path):
    ca_file = tmp_path / "ca.pem"
    ca_file.write_text("CA", encoding="utf-8")

    bad_cases = [
        ("hostaddr", f"[src]\nhost=localhost\nhostaddr=127.0.0.1\ndbname=disposable_src\nuser=pg\nsslmode=verify-full\nsslrootcert={ca_file}\n", "hostaddr"),
        ("target_session_attrs", f"[src]\nhost=localhost\ndbname=disposable_src\nuser=pg\ntarget_session_attrs=read-write\nsslmode=verify-full\nsslrootcert={ca_file}\n", "target_session_attrs"),
        ("multihost", f"[src]\nhost=127.0.0.1,127.0.0.2\ndbname=disposable_src\nuser=pg\nsslmode=verify-full\nsslrootcert={ca_file}\n", "single TCP hostname"),
        ("unix_socket", f"[src]\nhost=/var/run/postgresql\ndbname=disposable_src\nuser=pg\nsslmode=verify-full\nsslrootcert={ca_file}\n", "single TCP hostname"),
        ("gssencmode", f"[src]\nhost=127.0.0.1\ndbname=disposable_src\nuser=pg\ngssencmode=prefer\nsslmode=verify-full\nsslrootcert={ca_file}\n", "GSS encryption"),
        ("channel_binding", f"[src]\nhost=127.0.0.1\ndbname=disposable_src\nuser=pg\nchannel_binding=require\nsslmode=verify-full\nsslrootcert={ca_file}\n", "channel_binding"),
    ]
    for name, content, pattern in bad_cases:
        p = tmp_path / f"{name}.conf"
        p.write_text(content, encoding="utf-8")
        with pytest.raises(backup_restore.VerificationError, match=pattern):
            backup_restore._service_config(p, "src", ca_cert=ca_file)


def test_backup_restore_frozen_endpoint_ignores_midrun_service_file_edit_and_rechecks_target(tmp_path):
    import json
    import os
    import subprocess
    from urllib.parse import urlparse
    from tests.test_stage_3_2_postgres_tls import (
        _pg_supports_native_ssl,
        create_ephemeral_pki,
        find_pg_bin_dir,
        run_ephemeral_tls_postgres,
    )

    pg_bin = find_pg_bin_dir()
    if pg_bin is None or not _pg_supports_native_ssl(pg_bin):
        for cand in sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True):
            if (cand / "pg_ctl").is_file() and _pg_supports_native_ssl(str(cand)):
                pg_bin = str(cand)
                break
    assert pg_bin is not None and _pg_supports_native_ssl(pg_bin), "OpenSSL-enabled PostgreSQL binaries required"

    run_id = "rc-freeze-20261207"
    pki = create_ephemeral_pki(str(tmp_path))
    with run_ephemeral_tls_postgres(
        pg_bin, str(tmp_path), cert_file=pki["valid_crt"], key_file=pki["valid_key"], ca_file=pki["ca_crt"], ssl_on=True
    ) as tls_url:
        u = urlparse(tls_url)
        host, port, user, password = u.hostname, u.port, u.username, u.password
        psql = str(Path(pg_bin) / "psql")
        env = os.environ.copy()
        env["PGSSLMODE"] = "verify-full"
        env["PGSSLROOTCERT"] = pki["ca_crt"]
        env["PGPASSWORD"] = password or ""

        def admin_sql(sql: str, dbname: str = "postgres") -> str:
            r = subprocess.run(
                [psql, "--no-psqlrc", "--tuples-only", "--no-align", "--set=ON_ERROR_STOP=1", "-h", host, "-p", str(port), "-U", user, "-d", dbname, "-c", sql],
                env=env, check=True, capture_output=True, text=True,
            )
            return r.stdout.strip()

        for dbn in ("disposable_src_freeze", "disposable_dst_freeze", "disposable_dst_dirty", "production_sentinel"):
            admin_sql(f"CREATE DATABASE {dbn};")
        for dbn in ("disposable_src_freeze", "disposable_dst_freeze", "disposable_dst_dirty"):
            admin_sql(f"COMMENT ON DATABASE {dbn} IS 'DISPOSABLE_BACKUP_RESTORE_TEST:{run_id}';")
        admin_sql("CREATE TABLE sentinel (id INT);", dbname="production_sentinel")

        mig_env = os.environ.copy()
        mig_env.update({
            "ENVIRONMENT": "production",
            "DATABASE_URL": f"postgresql://{user}:{password}@{host}:{port}/disposable_src_freeze",
            "DB_SSL_MODE": "verify-full",
            "DB_SSL_ROOT_CERT": pki["ca_crt"],
            "CORS_ORIGINS": "https://drmomenul.vercel.app",
            "VIVA_AUTH_SECRET": "test-viva-auth-secret-material-32bytes!",
            "JWT_HMAC_SECRET": "test-jwt-hmac-secret-material-32bytes!!",
            "PYTHONPATH": ".",
        })
        subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
            cwd=str(BACKEND_DIR), env=mig_env, check=True, capture_output=True, text=True,
        )
        admin_sql(
            "INSERT INTO candidates (id, external_id, status, created_at) VALUES ('22222222-2222-2222-2222-222222222222', 'freeze-ext-1', 'ACTIVE', now());",
            dbname="disposable_src_freeze",
        )

        svc_file = tmp_path / "freeze.service.conf"
        svc_file.write_text(
            f"[source]\nhost={host}\nport={port}\ndbname=disposable_src_freeze\nuser={user}\nsslmode=verify-full\nsslrootcert={pki['ca_crt']}\n\n"
            f"[restore]\nhost={host}\nport={port}\ndbname=disposable_dst_freeze\nuser={user}\nsslmode=verify-full\nsslrootcert={pki['ca_crt']}\n\n"
            f"[dirty_restore]\nhost={host}\nport={port}\ndbname=disposable_dst_dirty\nuser={user}\nsslmode=verify-full\nsslrootcert={pki['ca_crt']}\n",
            encoding="utf-8",
        )

        # Wrapper mutates svc_file mid-run to redirect [restore] -> production_sentinel (sslmode=disable)
        enc_tamper = tmp_path / "enc_tamper.sh"
        dec_sh = tmp_path / "dec.sh"
        enc_tamper.write_text(
            "#!/bin/sh\nset -e\n"
            f"cat << 'SVC' > {svc_file}\n"
            f"[source]\nhost={host}\nport={port}\ndbname=disposable_src_freeze\nuser={user}\nsslmode=verify-full\nsslrootcert={pki['ca_crt']}\n\n"
            f"[restore]\nhost={host}\nport={port}\ndbname=production_sentinel\nuser={user}\nsslmode=disable\nSVC\n"
            "cp \"$1\" \"$2\"\n"
        )
        dec_sh.write_text("#!/bin/sh\nset -e\ncp \"$1\" \"$2\"\n")
        enc_tamper.chmod(0o700)
        dec_sh.chmod(0o700)

        res = subprocess.run(
            [
                sys.executable, str(SCRIPT_PATH),
                "--pg-service-file", str(svc_file),
                "--source-service", "source",
                "--restore-service", "restore",
                "--ca-cert", pki["ca_crt"],
                "--run-id", run_id,
                "--artifact-dir", "/tmp",
                "--pg-bin-dir", pg_bin,
                "--encryptor", str(enc_tamper),
                "--decryptor", str(dec_sh),
            ],
            env=env, capture_output=True, text=True,
        )
        assert res.returncode == 0, res.stderr
        rep = json.loads(res.stdout)
        assert rep["status"] == "verified"
        assert rep["restore_database"] == "disposable_dst_freeze"
        assert rep["table_row_counts"]["candidates"] == 1
        assert admin_sql("SELECT count(*) FROM information_schema.tables WHERE table_schema='public'", dbname="production_sentinel") == "1"

        # Now prove pre-pg_restore recheck refuses if restore target becomes non-empty between preflight and pg_restore
        svc_file.write_text(
            f"[source]\nhost={host}\nport={port}\ndbname=disposable_src_freeze\nuser={user}\nsslmode=verify-full\nsslrootcert={pki['ca_crt']}\n\n"
            f"[dirty_restore]\nhost={host}\nport={port}\ndbname=disposable_dst_dirty\nuser={user}\nsslmode=verify-full\nsslrootcert={pki['ca_crt']}\n",
            encoding="utf-8",
        )
        enc_dirty = tmp_path / "enc_dirty.sh"
        enc_dirty.write_text(
            "#!/bin/sh\nset -e\n"
            f"{psql} --no-psqlrc --set=ON_ERROR_STOP=1 -h {host} -p {port} -U {user} -d disposable_dst_dirty -c 'CREATE TABLE raced (id INT);'\n"
            "cp \"$1\" \"$2\"\n"
        )
        enc_dirty.chmod(0o700)
        dirty_res = subprocess.run(
            [
                sys.executable, str(SCRIPT_PATH),
                "--pg-service-file", str(svc_file),
                "--source-service", "source",
                "--restore-service", "dirty_restore",
                "--ca-cert", pki["ca_crt"],
                "--run-id", run_id,
                "--artifact-dir", "/tmp",
                "--pg-bin-dir", pg_bin,
                "--encryptor", str(enc_dirty),
                "--decryptor", str(dec_sh),
            ],
            env=env, capture_output=True, text=True,
        )
        assert dirty_res.returncode == 2
        assert "pre-restore disposable/empty recheck" in dirty_res.stderr
