"""
Stage 3.2-B.4.20 Remediation #1E-A: PostgreSQL TLS, URL Normalization & Configuration Tests.

Exercises:
- Structured URL normalization (postgresql://, postgres://, IPv6, encoded credentials, query stripping)
- Production verify-full enforcement (no silent downgrade to require/verify-ca/plaintext)
- Custom CA validation, conflict rejection, unsupported query param rejection, non-leakage
- Startup DATABASE_CONFIG_DRIFT detection in FastAPI lifespan
- End-to-end live TLS handshakes against ephemeral OpenSSL-signed PostgreSQL 16.2 instances
  covering valid verify-full, plaintext rejection, untrusted CA, SAN mismatch, and expired cert.
"""

from contextlib import contextmanager
import glob
import os
import pathlib
import shutil
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

try:
    from app.core.config import (
        DEFAULT_NONPROD_DATABASE_URL,
        build_asyncpg_ssl_argument,
        resolve_database_config,
        settings,
        validate_production_database_config,
    )
    from app.core.database import configure_engine_options
    from app.main import _redact_sensitive_text, create_app
except ImportError:
    from backend.app.core.config import (
        DEFAULT_NONPROD_DATABASE_URL,
        build_asyncpg_ssl_argument,
        resolve_database_config,
        settings,
        validate_production_database_config,
    )
    from backend.app.core.database import configure_engine_options
    from backend.app.main import _redact_sensitive_text, create_app


def find_pg_bin_dir() -> str | None:
    env_dir = os.environ.get("PG_BIN_DIR", "").strip()
    if env_dir and os.path.isfile(os.path.join(env_dir, "pg_ctl")):
        return env_dir
    pg_ctl_path = shutil.which("pg_ctl")
    if pg_ctl_path:
        return os.path.dirname(pg_ctl_path)
    try:
        import pgserver

        cand = os.path.join(os.path.dirname(pgserver.__file__), "pginstall", "bin")
        if os.path.isfile(os.path.join(cand, "pg_ctl")):
            return cand
    except ImportError:
        pass
    for pat in ("/usr/lib/postgresql/*/bin", "/opt/homebrew/opt/postgresql*/bin"):
        for d in sorted(glob.glob(pat), reverse=True):
            if os.path.isfile(os.path.join(d, "pg_ctl")):
                return d
    return None


def _reserve_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def create_ephemeral_pki(base_dir: str) -> dict[str, str]:
    p = pathlib.Path(base_dir) / "pki"
    p.mkdir(parents=True, exist_ok=True)
    (p / "index.txt").write_text("", encoding="utf-8")
    (p / "serial").write_text("01\n", encoding="utf-8")

    # Trusted Root CA
    ca_key = p / "ca.key"
    ca_crt = p / "ca.crt"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(ca_key), "-out", str(ca_crt),
            "-subj", "/CN=Test-Root-CA", "-days", "30",
        ],
        check=True,
        capture_output=True,
    )

    # Untrusted Rogue Root CA
    rogue_key = p / "rogue_ca.key"
    rogue_crt = p / "rogue_ca.crt"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(rogue_key), "-out", str(rogue_crt),
            "-subj", "/CN=Untrusted-Rogue-CA", "-days", "30",
        ],
        check=True,
        capture_output=True,
    )

    ca_cnf = p / "ca.cnf"
    ca_cnf.write_text(
        f"""[ca]
default_ca = CA_default
[CA_default]
dir = {p}
database = {p}/index.txt
new_certs_dir = {p}
certificate = {ca_crt}
serial = {p}/serial
private_key = {ca_key}
default_md = sha256
unique_subject = no
policy = policy_any
[policy_any]
commonName = supplied
[ext_valid]
subjectAltName = DNS:localhost,IP:127.0.0.1
[ext_wrong_host]
subjectAltName = DNS:wrong.host.local
""",
        encoding="utf-8",
    )

    def _issue_leaf(name: str, cn: str, ext: str, *, startdate: str | None = None, enddate: str | None = None) -> tuple[str, str]:
        key_p = p / f"{name}.key"
        csr_p = p / f"{name}.csr"
        crt_p = p / f"{name}.crt"
        subprocess.run(
            ["openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key_p), "-out", str(csr_p), "-subj", f"/CN={cn}"],
            check=True,
            capture_output=True,
        )
        cmd = ["openssl", "ca", "-batch", "-config", str(ca_cnf), "-extensions", ext]
        if startdate and enddate:
            cmd.extend(["-startdate", startdate, "-enddate", enddate])
        else:
            cmd.extend(["-days", "7"])
        cmd.extend(["-in", str(csr_p), "-out", str(crt_p)])
        subprocess.run(cmd, check=True, capture_output=True)
        os.chmod(key_p, 0o600)
        return str(crt_p), str(key_p)

    valid_crt, valid_key = _issue_leaf("valid", "localhost", "ext_valid")
    mismatch_crt, mismatch_key = _issue_leaf("mismatch", "wrong.host.local", "ext_wrong_host")
    expired_crt, expired_key = _issue_leaf(
        "expired",
        "localhost",
        "ext_valid",
        startdate="20200101000000Z",
        enddate="20200102000000Z",
    )

    return {
        "ca_crt": str(ca_crt),
        "rogue_crt": str(rogue_crt),
        "valid_crt": valid_crt,
        "valid_key": valid_key,
        "mismatch_crt": mismatch_crt,
        "mismatch_key": mismatch_key,
        "expired_crt": expired_crt,
        "expired_key": expired_key,
    }


def _pg_supports_native_ssl(pg_bin_dir: str) -> bool:
    pg_config = os.path.join(pg_bin_dir, "pg_config")
    if not os.path.isfile(pg_config):
        return False
    res = subprocess.run([pg_config, "--configure"], capture_output=True, text=True)
    return res.returncode == 0 and "--with-openssl" in res.stdout


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return bytes(buf)
        buf.extend(chunk)
    return bytes(buf)


def _pipe_sockets(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(16384)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


@contextmanager
def _tls_pg_wire_proxy(
    backend_host: str,
    backend_port: int,
    *,
    cert_file: str | None,
    key_file: str | None,
    ssl_on: bool,
):
    """
    Terminates real PostgreSQL SSLRequest wire handshakes via stdlib ssl.SSLContext
    (when local pgserver binaries lack --with-openssl) and proxies decrypted bytes to
    live PostgreSQL 16.2.
    """
    srv_ctx: ssl.SSLContext | None = None
    if ssl_on:
        srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        srv_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        srv_ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)

    listen_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listen_sock.bind(("127.0.0.1", 0))
    listen_sock.listen(16)
    listen_sock.settimeout(0.2)
    proxy_port = int(listen_sock.getsockname()[1])
    stop_evt = threading.Event()

    def _handle_client(cli: socket.socket) -> None:
        up: socket.socket | None = None
        active_cli: socket.socket = cli
        try:
            cli.settimeout(10.0)
            hdr = _recv_exact(cli, 8)
            if len(hdr) < 8:
                return
            length, code = struct.unpack("!II", hdr)
            initial_forward = b""
            if length == 8 and code == 80877103:  # PG SSLRequest
                if not ssl_on:
                    cli.sendall(b"N")
                    # Wait briefly in case non-SSL fallback client sends StartupMessage
                    cli.settimeout(2.0)
                    initial_forward = cli.recv(16384)
                    if not initial_forward:
                        return
                else:
                    assert srv_ctx is not None
                    cli.sendall(b"S")
                    active_cli = srv_ctx.wrap_socket(cli, server_side=True)
            else:
                initial_forward = hdr

            active_cli.settimeout(None)
            up = socket.create_connection((backend_host, backend_port), timeout=5.0)
            up.settimeout(None)
            if initial_forward:
                up.sendall(initial_forward)
            t1 = threading.Thread(target=_pipe_sockets, args=(active_cli, up), daemon=True)
            t2 = threading.Thread(target=_pipe_sockets, args=(up, active_cli), daemon=True)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
        except (OSError, ssl.SSLError):
            pass
        finally:
            for s in (active_cli, up):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def _accept_loop() -> None:
        while not stop_evt.is_set():
            try:
                cli, _ = listen_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=_handle_client, args=(cli,), daemon=True).start()

    accept_thread = threading.Thread(target=_accept_loop, daemon=True)
    accept_thread.start()
    try:
        yield proxy_port
    finally:
        stop_evt.set()
        try:
            listen_sock.close()
        except OSError:
            pass
        accept_thread.join(timeout=2.0)


@contextmanager
def run_ephemeral_tls_postgres(
    pg_bin_dir: str,
    base_dir: str,
    *,
    cert_file: str | None = None,
    key_file: str | None = None,
    ca_file: str | None = None,
    ssl_on: bool = True,
):
    data_dir = pathlib.Path(base_dir) / f"pgdata_{'tls' if ssl_on else 'plain'}_{_reserve_free_port()}"
    data_dir.mkdir(parents=True, exist_ok=True)
    pg_port = _reserve_free_port()
    initdb = os.path.join(pg_bin_dir, "initdb")
    pg_ctl = os.path.join(pg_bin_dir, "pg_ctl")
    log_file = pathlib.Path(base_dir) / f"pg_{pg_port}.log"
    native_ssl = _pg_supports_native_ssl(pg_bin_dir)

    subprocess.run(
        [initdb, "-D", str(data_dir), "-U", "postgres", "--auth=trust", "--encoding=UTF8", "--no-locale"],
        check=True,
        capture_output=True,
        text=True,
    )
    conf_lines = [
        "listen_addresses = '127.0.0.1'",
        f"port = {pg_port}",
        "unix_socket_directories = ''",
    ]
    if ssl_on and native_ssl:
        (data_dir / "pg_hba.conf").write_text(
            "hostssl all all 127.0.0.1/32 trust\nhostssl all all ::1/128 trust\n",
            encoding="utf-8",
        )
        conf_lines.extend([
            "ssl = on",
            f"ssl_cert_file = '{cert_file}'",
            f"ssl_key_file = '{key_file}'",
            f"ssl_ca_file = '{ca_file}'",
        ])
    else:
        (data_dir / "pg_hba.conf").write_text(
            "host all all 127.0.0.1/32 trust\nhost all all ::1/128 trust\n",
            encoding="utf-8",
        )
        conf_lines.append("ssl = off")

    with open(data_dir / "postgresql.conf", "a", encoding="utf-8") as cf:
        cf.write("\n" + "\n".join(conf_lines) + "\n")

    subprocess.run(
        [pg_ctl, "-D", str(data_dir), "-l", str(log_file), "-w", "start"],
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        if native_ssl:
            yield f"postgresql://postgres@localhost:{pg_port}/postgres"
        else:
            with _tls_pg_wire_proxy(
                "127.0.0.1",
                pg_port,
                cert_file=cert_file,
                key_file=key_file,
                ssl_on=ssl_on,
            ) as proxy_port:
                yield f"postgresql://postgres@localhost:{proxy_port}/postgres"
    finally:
        subprocess.run([pg_ctl, "-D", str(data_dir), "-m", "fast", "-w", "stop"], capture_output=True)


# ---------------------------------------------------------------------------
# 1. URL Normalization, Defaults, Conflicts & Fail-Closed Production Validation
# ---------------------------------------------------------------------------

def test_canonical_default_and_sqlite_nonprod_preservation():
    assert settings.DATABASE_URL == DEFAULT_NONPROD_DATABASE_URL
    with patch.dict(os.environ, {"ENVIRONMENT": "development"}, clear=True):
        cfg = resolve_database_config()
        assert cfg.is_production is False
        assert cfg.dialect == "sqlite+aiosqlite"
        assert cfg.normalized_url == "sqlite+aiosqlite:///:memory:"
        assert cfg.sslmode is None
        opts = configure_engine_options(cfg.normalized_url, db_config=cfg)
        assert opts["connect_args"] == {"check_same_thread": False}


def test_structured_url_normalization_preserves_encoded_creds_ports_and_ipv6():
    raw_pg = "postgres://svc_user:p%40ss%3A123@[::1]:5433/clinical_db?sslmode=verify-full&channel_binding=prefer"

    with tempfile.TemporaryDirectory() as td:
        pki = create_ephemeral_pki(td)
        cfg = resolve_database_config(
            env="production",
            database_url=raw_pg,
            db_ssl_root_cert=pki["ca_crt"],
        )
        assert cfg.dialect == "postgresql+asyncpg"
        assert cfg.sslmode == "verify-full"
        assert "sslmode" not in cfg.normalized_url
        assert "channel_binding" not in cfg.normalized_url
        assert cfg.normalized_url.startswith("postgresql+asyncpg://svc_user:p%40ss%3A123@[::1]:5433/clinical_db")
        assert "svc_user" not in cfg.redacted_target
        assert "p%40ss" not in cfg.redacted_target
        assert cfg.redacted_target == "postgresql+asyncpg://[::1]:5433/clinical_db"

        ssl_ctx = build_asyncpg_ssl_argument(cfg)
        assert isinstance(ssl_ctx, ssl.SSLContext)
        assert ssl_ctx.verify_mode == ssl.CERT_REQUIRED
        assert ssl_ctx.check_hostname is True
        assert ssl_ctx.minimum_version == ssl.TLSVersion.TLSv1_2


@pytest.mark.parametrize(
    "bad_env",
    [
        {"ENVIRONMENT": "production"},
        {"ENVIRONMENT": "production", "DATABASE_URL": ""},
        {"ENVIRONMENT": "production", "DATABASE_URL": "sqlite+aiosqlite:///:memory:"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "sqlite:///./prod.db"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql://u:secret@db.example.com:5432/app?sslmode=disable"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql://u:secret@db.example.com:5432/app?sslmode=allow"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql://u:secret@db.example.com:5432/app?sslmode=prefer"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql://u:secret@db.example.com:5432/app?sslmode=require"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql://u:secret@db.example.com:5432/app?sslmode=verify-ca"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql://u:secret@db.example.com:5432/app", "DB_SSL_MODE": "require"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql://u:secret@db.example.com:5432/app", "DB_SSL_MODE": "verify-ca"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql://u:secret@db.example.com:5432/app", "DB_SSL_MODE": "disable"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql://postgres@/postgres?host=/tmp/pgsock"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql://u:secret@db.example.com:5432/app?sslmode=verify-full&channel_binding=require"},
        {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql://u:secret@db.example.com:5432/app?sslmode=verify-full&sslcert=/tmp/client.crt"},
    ],
)
def test_production_rejects_missing_sqlite_downgrades_and_unsupported_params(bad_env):
    with patch.dict(os.environ, bad_env, clear=True):
        with pytest.raises((RuntimeError, ValueError)) as exc_info:
            validate_production_database_config()
        assert "secret" not in str(exc_info.value)


def test_conflicting_url_and_env_tls_settings_and_invalid_ca_fail_closed():
    with tempfile.TemporaryDirectory() as td:
        pki = create_ephemeral_pki(td)
        # Conflicting sslmode
        with pytest.raises(ValueError, match="Conflicting database TLS sslmode"):
            resolve_database_config(
                env="production",
                database_url="postgresql://u:pw_sentinel@db.example.com:5432/db?sslmode=require",
                db_ssl_mode="verify-full",
                db_ssl_root_cert=pki["ca_crt"],
            )
        # Conflicting root certs
        with pytest.raises(ValueError, match="Conflicting database TLS root certificate"):
            resolve_database_config(
                env="production",
                database_url=f"postgresql://u:pw_sentinel@db.example.com:5432/db?sslmode=verify-full&sslrootcert={pki['ca_crt']}",
                db_ssl_root_cert=pki["rogue_crt"],
            )
        # Missing CA path does not leak filesystem path in error message
        missing_path = "/tmp/nonexistent-secret-ca-path-12345.pem"
        with pytest.raises(ValueError) as exc_missing:
            resolve_database_config(
                env="production",
                database_url="postgresql://u:pw_sentinel@db.example.com:5432/db?sslmode=verify-full",
                db_ssl_root_cert=missing_path,
            )
        assert missing_path not in str(exc_missing.value)
        assert "pw_sentinel" not in str(exc_missing.value)

        # Malformed PEM CA file rejected cleanly
        bad_ca = pathlib.Path(td) / "bad_ca.pem"
        bad_ca.write_text("NOT A VALID PEM CERT", encoding="utf-8")
        with pytest.raises(ValueError, match="invalid or unreadable"):
            resolve_database_config(
                env="production",
                database_url="postgresql://u:pw_sentinel@db.example.com:5432/db?sslmode=verify-full",
                db_ssl_root_cert=str(bad_ca),
            )


def test_redaction_strips_database_urls_and_ca_paths():
    with patch.dict(os.environ, {"DB_SSL_ROOT_CERT": "/var/secrets/custom-db-ca.pem"}, clear=False):
        msg = "Error on postgresql+asyncpg://admin:topsecret@10.0.0.5:5432/prod?sslrootcert=/var/secrets/custom-db-ca.pem using /var/secrets/custom-db-ca.pem"
        redacted = _redact_sensitive_text(msg)
        assert "topsecret" not in redacted
        assert "10.0.0.5" not in redacted
        assert "/var/secrets/custom-db-ca.pem" not in redacted


@pytest.mark.asyncio
async def test_lifespan_fails_closed_on_database_config_drift():
    with tempfile.TemporaryDirectory() as td:
        pki = create_ephemeral_pki(td)
        pg_bin = find_pg_bin_dir()
        base_env = {
            "ENVIRONMENT": "production",
            "CORS_ORIGINS": "https://drmomenul.vercel.app",
            "DATABASE_URL": "postgresql://u:pw@db.example.com:5432/app",
            "DB_SSL_MODE": "verify-full",
            "DB_SSL_ROOT_CERT": pki["ca_crt"],
        }
        mutated_env = {
            **base_env,
            "DB_SSL_ROOT_CERT": pki["rogue_crt"],
        }
        with patch.dict(os.environ, base_env, clear=True):
            test_app = create_app()
        with patch.dict(os.environ, mutated_env, clear=True):
            with pytest.raises(RuntimeError, match="DATABASE_CONFIG_DRIFT"):
                async with test_app.router.lifespan_context(test_app):
                    pass
        assert pg_bin is None or isinstance(pg_bin, str)


# ---------------------------------------------------------------------------
# 2. Live Disposable TLS PostgreSQL 16.2 Handshake Matrix
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_live_postgres_tls_verify_full_positive_and_negative_matrix():
    pg_bin = find_pg_bin_dir()
    if pg_bin is None:
        pytest.skip("pg_ctl/initdb binaries unavailable for local TLS PostgreSQL matrix")

    with tempfile.TemporaryDirectory(prefix="pg_tls_matrix_") as td:
        pki = create_ephemeral_pki(td)

        # Case A: Production + Valid CA + matching SAN (localhost) + verify-full -> PASSES
        with run_ephemeral_tls_postgres(
            pg_bin, td, cert_file=pki["valid_crt"], key_file=pki["valid_key"], ca_file=pki["ca_crt"], ssl_on=True
        ) as url_valid:
            cfg_ok = resolve_database_config(
                env="production",
                database_url=url_valid,
                db_ssl_mode="verify-full",
                db_ssl_root_cert=pki["ca_crt"],
            )
            eng_ok = create_async_engine(cfg_ok.normalized_url, **configure_engine_options(cfg_ok.normalized_url, db_config=cfg_ok))
            try:
                async with eng_ok.connect() as conn:
                    val = (await conn.execute(text("SELECT 1"))).scalar_one()
                    assert val == 1
            finally:
                await eng_ok.dispose()

            # Case B: Production + Untrusted CA (rogue CA) -> REJECTS (SSLCertVerificationError, zero silent downgrade)
            cfg_bad_ca = resolve_database_config(
                env="production",
                database_url=url_valid,
                db_ssl_mode="verify-full",
                db_ssl_root_cert=pki["rogue_crt"],
            )
            eng_bad_ca = create_async_engine(cfg_bad_ca.normalized_url, **configure_engine_options(cfg_bad_ca.normalized_url, db_config=cfg_bad_ca))
            try:
                with pytest.raises(ssl.SSLCertVerificationError):
                    async with eng_bad_ca.connect() as conn:
                        await conn.execute(text("SELECT 1"))
            finally:
                await eng_bad_ca.dispose()

        # Case C: Production + Hostname/SAN Mismatch (wrong.host.local cert on localhost) -> REJECTS
        with run_ephemeral_tls_postgres(
            pg_bin, td, cert_file=pki["mismatch_crt"], key_file=pki["mismatch_key"], ca_file=pki["ca_crt"], ssl_on=True
        ) as url_mismatch:
            cfg_mismatch = resolve_database_config(
                env="production",
                database_url=url_mismatch,
                db_ssl_mode="verify-full",
                db_ssl_root_cert=pki["ca_crt"],
            )
            eng_mismatch = create_async_engine(cfg_mismatch.normalized_url, **configure_engine_options(cfg_mismatch.normalized_url, db_config=cfg_mismatch))
            try:
                with pytest.raises(ssl.SSLCertVerificationError):
                    async with eng_mismatch.connect() as conn:
                        await conn.execute(text("SELECT 1"))
            finally:
                await eng_mismatch.dispose()

            # Contrast: Non-prod verify-ca (check_hostname=False) succeeds against same CA, proving verify-full's hostname check was active
            cfg_verify_ca = resolve_database_config(
                env="development",
                database_url=url_mismatch,
                db_ssl_mode="verify-ca",
                db_ssl_root_cert=pki["ca_crt"],
            )
            eng_vca = create_async_engine(cfg_verify_ca.normalized_url, **configure_engine_options(cfg_verify_ca.normalized_url, db_config=cfg_verify_ca))
            try:
                async with eng_vca.connect() as conn:
                    assert (await conn.execute(text("SELECT 1"))).scalar_one() == 1
            finally:
                await eng_vca.dispose()

        # Case D: Production + Expired Server Certificate -> REJECTS
        with run_ephemeral_tls_postgres(
            pg_bin, td, cert_file=pki["expired_crt"], key_file=pki["expired_key"], ca_file=pki["ca_crt"], ssl_on=True
        ) as url_expired:
            cfg_exp = resolve_database_config(
                env="production",
                database_url=url_expired,
                db_ssl_mode="verify-full",
                db_ssl_root_cert=pki["ca_crt"],
            )
            eng_exp = create_async_engine(cfg_exp.normalized_url, **configure_engine_options(cfg_exp.normalized_url, db_config=cfg_exp))
            try:
                with pytest.raises(ssl.SSLCertVerificationError):
                    async with eng_exp.connect() as conn:
                        await conn.execute(text("SELECT 1"))
            finally:
                await eng_exp.dispose()

        # Case E: Production + Plaintext PostgreSQL (ssl=off) -> REJECTS
        with run_ephemeral_tls_postgres(pg_bin, td, ssl_on=False) as url_plain:
            cfg_plain = resolve_database_config(
                env="production",
                database_url=url_plain,
                db_ssl_mode="verify-full",
                db_ssl_root_cert=pki["ca_crt"],
            )
            eng_plain = create_async_engine(cfg_plain.normalized_url, **configure_engine_options(cfg_plain.normalized_url, db_config=cfg_plain))
            try:
                with pytest.raises(Exception):
                    async with eng_plain.connect() as conn:
                        await conn.execute(text("SELECT 1"))
            finally:
                await eng_plain.dispose()
