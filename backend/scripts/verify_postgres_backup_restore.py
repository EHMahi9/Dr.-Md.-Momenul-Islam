#!/usr/bin/env python3
"""Verify a PostgreSQL logical backup/restore using disposable databases only.

This is an operator-invoked verification tool, not a production backup scheduler.
It requires both databases to carry a run-specific disposable marker and refuses
non-empty restore targets. Credentials are supplied through libpq environment files
and operator-controlled environment variables, never embedded in this source.
"""
from __future__ import annotations

import argparse
import asyncio
import configparser
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any


BACKEND_DIR = Path(__file__).resolve().parents[1]
APP_TABLES = (
    "candidates",
    "candidate_sessions",
    "candidate_turns",
    "evaluations",
    "emergency_audits",
    "idempotency_records",
    "nonce_ledger",
)
MANAGED_TABLES = (*APP_TABLES, "alembic_version")
DISPOSABLE_PREFIX = "disposable_"
DISPOSABLE_MARKER_PREFIX = "DISPOSABLE_BACKUP_RESTORE_TEST:"
SERVICE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,63}$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
FORBIDDEN_ROUTING_KEYS = frozenset(
    {
        "hostaddr",
        "target_session_attrs",
        "service",
        "servicefile",
        "channel_binding",
        "sslnegotiation",
        "krbsrvname",
        "gsslib",
        "require_auth",
        "load_balance_hosts",
    }
)
FORBIDDEN_ENV_OVERRIDES = frozenset(
    {
        "PGHOSTADDR",
        "PGTARGETSESSIONATTRS",
        "PGLOADBALANCEHOSTS",
        "PGSSLNEGOTIATION",
        "PGREQUIREAUTH",
        "PGKRBSRVNAME",
        "PGSERVICE",
        "PGSERVICEFILE",
        "PGCHANNELBINDING",
    }
)
STRIPPED_CLIENT_ENV_VARS = frozenset(
    {
        *FORBIDDEN_ENV_OVERRIDES,
        "PGHOST",
        "PGPORT",
        "PGDATABASE",
        "PGUSER",
        "PGGSSLIB",
    }
)


class VerificationError(RuntimeError):
    """Safe operator-facing failure; never includes DSNs or credentials."""


@dataclass(frozen=True)
class FrozenEndpoint:
    """Single immutable TCP PostgreSQL endpoint shared across libpq and SQLAlchemy."""

    service_label: str
    host: str
    port: int
    dbname: str
    user: str
    ca_cert: Path
    password: str | None = None


def _escape_conninfo_value(value: str) -> str:
    if any(ch in value for ch in ("\n", "\r", "\0")):
        raise VerificationError("PostgreSQL connection setting contains illegal control characters")
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _service_config(
    service_file: Path,
    service_name: str,
    *,
    ca_cert: Path | None = None,
) -> FrozenEndpoint:
    if not SERVICE_NAME_RE.fullmatch(service_name):
        raise VerificationError("Service names may contain only letters, digits, dot, underscore, and hyphen")
    parser = configparser.ConfigParser(interpolation=None)
    try:
        loaded = parser.read(service_file, encoding="utf-8")
    except (OSError, configparser.Error) as exc:
        raise VerificationError("Could not read the operator-supplied libpq service file") from exc
    if not loaded or not parser.has_section(service_name):
        raise VerificationError(f"Service '{service_name}' is not defined in the supplied service file")
    section = parser[service_name]
    lowered_keys = {k.strip().lower(): v for k, v in section.items()}
    for forbidden in sorted(FORBIDDEN_ROUTING_KEYS):
        if forbidden in lowered_keys:
            raise VerificationError(
                f"Service '{service_name}' must not configure routing or auth override '{forbidden}'"
            )
    for key in ("host", "dbname", "user"):
        if not lowered_keys.get(key, "").strip():
            raise VerificationError(f"Service '{service_name}' is missing required field '{key}'")

    host = lowered_keys["host"].strip()
    if "," in host or host.startswith("/") or any(ch.isspace() for ch in host):
        raise VerificationError(
            f"Service '{service_name}' host must be a single TCP hostname or IP address"
        )
    port_raw = lowered_keys.get("port", "5432").strip()
    if "," in port_raw:
        raise VerificationError(f"Service '{service_name}' port must specify a single TCP port")
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise VerificationError(f"Service '{service_name}' port is not a valid integer") from exc
    if not 1 <= port <= 65535:
        raise VerificationError(f"Service '{service_name}' port must be between 1 and 65535")

    dbname = lowered_keys["dbname"].strip()
    user = lowered_keys["user"].strip()
    sslmode = lowered_keys.get("sslmode", "").strip().lower()
    if sslmode != "verify-full":
        raise VerificationError(
            f"Service '{service_name}' must explicitly specify sslmode=verify-full (service-file precedence prevents downgrade)"
        )
    gssencmode = lowered_keys.get("gssencmode", "disable").strip().lower()
    if gssencmode != "disable":
        raise VerificationError(
            f"Service '{service_name}' must not enable GSS encryption (set gssencmode=disable or omit)"
        )
    raw_root_cert = lowered_keys.get("sslrootcert", "").strip()
    if ca_cert is not None:
        if not raw_root_cert:
            raise VerificationError(
                f"Service '{service_name}' must explicitly specify sslrootcert matching --ca-cert"
            )
        try:
            resolved_service_ca = Path(raw_root_cert).expanduser().resolve()
            resolved_arg_ca = ca_cert.expanduser().resolve()
        except OSError as exc:
            raise VerificationError(f"Service '{service_name}' has an invalid sslrootcert path") from exc
        if resolved_service_ca != resolved_arg_ca:
            raise VerificationError(
                f"Service '{service_name}' sslrootcert does not match --ca-cert"
            )
        resolved_ca = resolved_arg_ca
    else:
        if not raw_root_cert:
            raise VerificationError(f"Service '{service_name}' is missing required field 'sslrootcert'")
        resolved_ca = Path(raw_root_cert).expanduser().resolve()

    return FrozenEndpoint(
        service_label=service_name,
        host=host,
        port=port,
        dbname=dbname,
        user=user,
        ca_cert=resolved_ca,
        password=lowered_keys.get("password"),
    )


def _libpq_conninfo(endpoint: FrozenEndpoint) -> str:
    ca_str = str(endpoint.ca_cert.expanduser().resolve())
    parts = [
        f"host={_escape_conninfo_value(endpoint.host)}",
        f"port={endpoint.port}",
        f"dbname={_escape_conninfo_value(endpoint.dbname)}",
        f"user={_escape_conninfo_value(endpoint.user)}",
        "sslmode=verify-full",
        f"sslrootcert={_escape_conninfo_value(ca_str)}",
        "gssencmode=disable",
        "connect_timeout=10",
    ]
    return " ".join(parts)


def _command_path(pg_bin_dir: Path, name: str) -> str:
    candidate = pg_bin_dir / name
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    resolved = shutil.which(name)
    if resolved:
        return resolved
    raise VerificationError(f"Required PostgreSQL client executable is unavailable: {name}")


def _run_process(argv: list[str], env: dict[str, str], *, operation: str, log_path: Path) -> str:
    try:
        result = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise VerificationError(f"Could not start {operation}; check the configured executable") from exc
    # Keep raw client diagnostics private in the temporary artifact directory. They can
    # contain host/database metadata, so never echo them into the normal report.
    log_path.write_text(result.stderr or "", encoding="utf-8")
    log_path.chmod(0o600)
    if result.returncode != 0:
        raise VerificationError(f"{operation} failed with exit status {result.returncode}; inspect the private run log")
    return result.stdout.strip()


def _endpoint_env(base_env: dict[str, str], endpoint: FrozenEndpoint) -> dict[str, str]:
    child_env = dict(base_env)
    for key in STRIPPED_CLIENT_ENV_VARS:
        child_env.pop(key, None)
    child_env["PGSSLMODE"] = "verify-full"
    child_env["PGSSLROOTCERT"] = str(endpoint.ca_cert)
    child_env["PGGSSENCMODE"] = "disable"
    if not child_env.get("PGPASSWORD") and endpoint.password is not None:
        child_env["PGPASSWORD"] = endpoint.password
    return child_env


def _psql(
    psql: str,
    endpoint: FrozenEndpoint | str,
    sql: str,
    env: dict[str, str],
    log_path: Path,
    *,
    ca_cert: Path | None = None,
) -> str:
    if isinstance(endpoint, FrozenEndpoint):
        conninfo = _libpq_conninfo(endpoint)
        exec_env = _endpoint_env(env, endpoint)
    else:
        conninfo = f"service={endpoint}"
        exec_env = env
    return _run_process(
        [
            psql,
            "--no-psqlrc",
            "--quiet",
            "--tuples-only",
            "--no-align",
            "--field-separator=\t",
            "--set=ON_ERROR_STOP=1",
            f"--dbname={conninfo}",
            f"--command={sql}",
        ],
        exec_env,
        operation="psql verification query",
        log_path=log_path,
    )


def _database_identity(
    psql: str,
    endpoint: FrozenEndpoint | str,
    run_id: str,
    env: dict[str, str],
    log_dir: Path,
    *,
    ca_cert: Path | None = None,
    log_tag: str | None = None,
) -> tuple[str, int]:
    service_label = endpoint.service_label if isinstance(endpoint, FrozenEndpoint) else endpoint
    tag = log_tag or f"identity-{service_label}"
    query = (
        "SELECT current_database(), "
        "COALESCE(shobj_description(d.oid, 'pg_database'), ''), "
        "(SELECT count(*) FROM pg_class c "
        " JOIN pg_namespace n ON n.oid = c.relnamespace "
        " WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') "
        " AND n.nspname NOT LIKE 'pg_toast%' "
        " AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')), "
        "current_schema(), "
        "(SELECT count(*) FROM pg_namespace n "
        " WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'public') "
        " AND n.nspname NOT LIKE 'pg_toast%' "
        " AND n.nspname NOT LIKE 'pg_temp_%'), "
        "COALESCE((SELECT ssl::text FROM pg_stat_ssl WHERE pid = pg_backend_pid()), 'f') "
        "FROM pg_database d WHERE d.datname = current_database()"
    )
    output = _psql(psql, endpoint, query, env, log_dir / f"{tag}.stderr.log", ca_cert=ca_cert)
    fields = output.split("\t")
    if len(fields) != 6:
        raise VerificationError(f"Could not positively identify database for service '{service_label}'")
    database_name, comment, object_count_raw, schema_name, extra_schemas_raw, ssl_active = fields
    expected_comment = f"{DISPOSABLE_MARKER_PREFIX}{run_id}"
    if not database_name.startswith(DISPOSABLE_PREFIX) or comment != expected_comment:
        raise VerificationError(
            f"Refusing service '{service_label}': database is not positively marked disposable for this run"
        )
    if schema_name != "public":
        raise VerificationError(f"Refusing service '{service_label}': managed application schema must be public")
    if ssl_active.strip().lower() not in {"t", "true", "on", "1"}:
        raise VerificationError(f"Refusing service '{service_label}': PostgreSQL client connection is not using TLS")
    try:
        object_count = int(object_count_raw)
        extra_schema_count = int(extra_schemas_raw)
    except ValueError as exc:
        raise VerificationError(f"Could not read object counts for service '{service_label}'") from exc
    if extra_schema_count != 0:
        raise VerificationError(
            f"Refusing service '{service_label}': unexpected non-public schemas exist outside public"
        )
    return database_name, object_count


def _psql_json(
    psql: str,
    endpoint: FrozenEndpoint | str,
    query: str,
    env: dict[str, str],
    log_path: Path,
    *,
    ca_cert: Path | None = None,
) -> dict[str, Any]:
    output = _psql(psql, endpoint, query, env, log_path, ca_cert=ca_cert)
    try:
        value = json.loads(output)
    except json.JSONDecodeError as exc:
        raise VerificationError("A PostgreSQL verification query returned malformed JSON") from exc
    if not isinstance(value, dict):
        raise VerificationError("A PostgreSQL verification query did not return an object")
    return value


def _row_count_query() -> str:
    pairs = ", ".join(
        f"'{table}', (SELECT count(*) FROM public.{table})" for table in APP_TABLES
    )
    return f"SELECT json_build_object({pairs})::text"


def _integrity_query() -> str:
    return """
    SELECT json_build_object(
      'orphan_candidate_sessions', (SELECT count(*) FROM candidate_sessions s LEFT JOIN candidates c ON c.id=s.candidate_id WHERE c.id IS NULL),
      'orphan_candidate_turns', (SELECT count(*) FROM candidate_turns t LEFT JOIN candidate_sessions s ON s.id=t.session_id WHERE s.id IS NULL),
      'orphan_evaluations', (SELECT count(*) FROM evaluations e LEFT JOIN candidate_turns t ON t.id=e.turn_id WHERE t.id IS NULL),
      'orphan_emergency_audits', (SELECT count(*) FROM emergency_audits a LEFT JOIN candidate_sessions s ON s.id=a.session_id WHERE a.session_id IS NOT NULL AND s.id IS NULL),
      'invalid_idle_ttl', (SELECT count(*) FROM candidate_sessions WHERE idle_ttl_sec <= 0),
      'out_of_range_evaluations', (SELECT count(*) FROM evaluations WHERE score < 0 OR score > 1)
    )::text
    """


async def _verify_schema(database_url: str, ca_cert: Path) -> str:
    # Load the accepted verifier only after the target connection settings are explicit.
    os.environ["ENVIRONMENT"] = "production"
    os.environ["DATABASE_URL"] = database_url
    os.environ["DB_SSL_MODE"] = "verify-full"
    os.environ["DB_SSL_ROOT_CERT"] = str(ca_cert)
    sys.path.insert(0, str(BACKEND_DIR))
    from app.core.config import resolve_database_config
    from app.core.database import configure_engine_options
    from app.core.migrations import verify_production_schema
    from sqlalchemy.ext.asyncio import create_async_engine

    cfg = resolve_database_config(
        env="production",
        database_url=database_url,
        db_ssl_mode="verify-full",
        db_ssl_root_cert=str(ca_cert),
    )
    engine = create_async_engine(
        cfg.normalized_url,
        **configure_engine_options(cfg.normalized_url, db_config=cfg),
    )
    try:
        async with engine.connect() as conn:
            return await conn.run_sync(verify_production_schema)
    finally:
        await engine.dispose()


def _sqlalchemy_url(endpoint: FrozenEndpoint, password: str | None) -> str:
    from sqlalchemy.engine import URL

    return URL.create(
        "postgresql+asyncpg",
        username=endpoint.user,
        password=password,
        host=endpoint.host,
        port=endpoint.port,
        database=endpoint.dbname,
    ).render_as_string(hide_password=False)


def _run_wrapper(executable: Path, input_path: Path, output_path: Path, env: dict[str, str], operation: str, log_path: Path) -> None:
    if not executable.is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
        raise VerificationError(f"{operation} wrapper must be an absolute executable file")
    _run_process([str(executable), str(input_path), str(output_path)], env, operation=operation, log_path=log_path)
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise VerificationError(f"{operation} wrapper did not create its output artifact")
    output_path.chmod(0o600)


def _verify_arguments(args: argparse.Namespace) -> tuple[FrozenEndpoint, FrozenEndpoint, dict[str, str]]:
    if not RUN_ID_RE.fullmatch(args.run_id):
        raise VerificationError("run-id must contain 8-64 ASCII letters, digits, underscores, or hyphens")
    if not args.pg_service_file.is_file():
        raise VerificationError("An existing libpq service file is required")
    if not args.ca_cert.is_file():
        raise VerificationError("A CA certificate file is required for verify-full TLS")
    if os.environ.get("PGSSLMODE", "").lower() != "verify-full":
        raise VerificationError("PGSSLMODE must be set to verify-full")
    for env_key in sorted(FORBIDDEN_ENV_OVERRIDES):
        if os.environ.get(env_key, "").strip():
            raise VerificationError(
                f"Inherited libpq routing/auth override environment variable '{env_key}' is prohibited"
            )
    if (args.encryptor is not None) != (args.decryptor is not None):
        raise VerificationError("encryptor and decryptor wrappers must be supplied together")
    if (args.storage_upload_wrapper is None) != (args.storage_download_wrapper is None):
        raise VerificationError("storage upload and download wrappers must be supplied together")
    if args.storage_upload_wrapper is not None and args.encryptor is None:
        raise VerificationError("refusing to upload a plaintext backup; configure encryption wrappers")
    source_endpoint = _service_config(args.pg_service_file, args.source_service, ca_cert=args.ca_cert)
    target_endpoint = _service_config(args.pg_service_file, args.restore_service, ca_cert=args.ca_cert)
    if (
        source_endpoint.host == target_endpoint.host
        and source_endpoint.port == target_endpoint.port
        and source_endpoint.dbname == target_endpoint.dbname
    ):
        raise VerificationError("source and restore databases must be distinct")
    env = os.environ.copy()
    for key in STRIPPED_CLIENT_ENV_VARS:
        env.pop(key, None)
    env["PGSSLMODE"] = "verify-full"
    env["PGSSLROOTCERT"] = str(args.ca_cert.expanduser().resolve())
    env["PGGSSENCMODE"] = "disable"
    return source_endpoint, target_endpoint, env


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-service-file", type=Path, required=True)
    parser.add_argument("--source-service", required=True)
    parser.add_argument("--restore-service", required=True)
    parser.add_argument("--ca-cert", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--artifact-dir", type=Path, default=Path("/tmp"))
    parser.add_argument("--pg-bin-dir", type=Path, default=Path("/usr/bin"))
    parser.add_argument("--encryptor", type=Path)
    parser.add_argument("--decryptor", type=Path)
    parser.add_argument("--storage-upload-wrapper", type=Path)
    parser.add_argument("--storage-download-wrapper", type=Path)
    args = parser.parse_args()

    try:
        source_endpoint, target_endpoint, env = _verify_arguments(args)
        artifact_dir = args.artifact_dir.resolve()
        if not artifact_dir.is_relative_to(Path("/tmp").resolve()):
            raise VerificationError("verification artifacts must be created below /tmp")
        artifact_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        psql = _command_path(args.pg_bin_dir, "psql")
        pg_dump = _command_path(args.pg_bin_dir, "pg_dump")
        pg_restore = _command_path(args.pg_bin_dir, "pg_restore")

        with tempfile.TemporaryDirectory(prefix="pg_backup_restore_verify_", dir=artifact_dir) as temp:
            run_dir = Path(temp)
            run_dir.chmod(0o700)
            source_name, _ = _database_identity(
                psql, source_endpoint, args.run_id, env, run_dir, log_tag="identity-source-preflight"
            )
            target_name, target_object_count = _database_identity(
                psql, target_endpoint, args.run_id, env, run_dir, log_tag="identity-restore-preflight"
            )
            if (
                source_endpoint.host == target_endpoint.host
                and source_endpoint.port == target_endpoint.port
                and source_name == target_name
            ):
                raise VerificationError("source and restore database identities must differ")
            if target_object_count != 0:
                raise VerificationError("restore target must be an empty disposable database")

            password = env.get("PGPASSWORD")
            source_url = _sqlalchemy_url(source_endpoint, password or source_endpoint.password)
            target_url = _sqlalchemy_url(target_endpoint, password or target_endpoint.password)
            source_revision = asyncio.run(_verify_schema(source_url, source_endpoint.ca_cert))
            source_counts = _psql_json(
                psql, source_endpoint, _row_count_query(), env, run_dir / "source-counts.stderr.log"
            )

            source_conninfo = _libpq_conninfo(source_endpoint)
            dump_path = run_dir / "logical-backup.dump"
            _run_process(
                [
                    pg_dump,
                    "--format=custom",
                    "--schema=public",
                    "--no-owner",
                    "--no-acl",
                    f"--file={dump_path}",
                    f"--dbname={source_conninfo}",
                ],
                _endpoint_env(env, source_endpoint),
                operation="pg_dump",
                log_path=run_dir / "pg-dump.stderr.log",
            )
            dump_path.chmod(0o600)
            plain_dump_sha = _sha256(dump_path)

            artifact_path = dump_path
            encryption_mode = "temporary plaintext dump (disposable verification only)"
            if args.encryptor is not None:
                artifact_path = run_dir / "logical-backup.dump.enc"
                _run_wrapper(args.encryptor, dump_path, artifact_path, env, "backup encryption", run_dir / "encryptor.stderr.log")
                encryption_mode = "operator-supplied encryption wrapper"
            artifact_sha = _sha256(artifact_path)

            if args.storage_upload_wrapper is not None:
                if (
                    not args.storage_upload_wrapper.is_absolute()
                    or not args.storage_upload_wrapper.is_file()
                    or not os.access(args.storage_upload_wrapper, os.X_OK)
                ):
                    raise VerificationError("storage upload wrapper must be an absolute executable file")
                _run_process(
                    [str(args.storage_upload_wrapper), str(artifact_path)],
                    env,
                    operation="operator storage upload",
                    log_path=run_dir / "storage-upload.stderr.log",
                )

            download_source = artifact_path
            if args.storage_download_wrapper is not None:
                if (
                    not args.storage_download_wrapper.is_absolute()
                    or not args.storage_download_wrapper.is_file()
                    or not os.access(args.storage_download_wrapper, os.X_OK)
                ):
                    raise VerificationError("storage download wrapper must be an absolute executable file")
                download_source = run_dir / "downloaded-backup"
                _run_process(
                    [str(args.storage_download_wrapper), str(download_source)],
                    env,
                    operation="operator storage download",
                    log_path=run_dir / "storage-download.stderr.log",
                )
                if not download_source.is_file() or _sha256(download_source) != artifact_sha:
                    raise VerificationError("downloaded backup checksum does not match the uploaded artifact")
                download_source.chmod(0o600)

            restore_dump = dump_path
            if args.decryptor is not None:
                restore_dump = run_dir / "restore.dump"
                _run_wrapper(args.decryptor, download_source, restore_dump, env, "backup decryption", run_dir / "decryptor.stderr.log")
                if _sha256(restore_dump) != plain_dump_sha:
                    raise VerificationError("decrypted backup checksum does not match the created logical dump")

            # Recheck the marked, empty target on the frozen connection immediately before pg_restore.
            pre_restore_target_name, pre_restore_object_count = _database_identity(
                psql, target_endpoint, args.run_id, env, run_dir, log_tag="identity-restore-prerestore"
            )
            if pre_restore_target_name != target_name or pre_restore_object_count != 0:
                raise VerificationError("restore target failed immediate pre-restore disposable/empty recheck")

            restore_conninfo = _libpq_conninfo(target_endpoint)
            _run_process(
                [
                    pg_restore,
                    "--exit-on-error",
                    "--single-transaction",
                    "--schema=public",
                    "--no-owner",
                    "--no-acl",
                    f"--dbname={restore_conninfo}",
                    str(restore_dump),
                ],
                _endpoint_env(env, target_endpoint),
                operation="pg_restore into disposable target",
                log_path=run_dir / "pg-restore.stderr.log",
            )
            target_revision = asyncio.run(_verify_schema(target_url, target_endpoint.ca_cert))
            target_counts = _psql_json(
                psql, target_endpoint, _row_count_query(), env, run_dir / "target-counts.stderr.log"
            )
            if source_counts != target_counts:
                raise VerificationError("restored table row counts do not match the disposable source")
            integrity = _psql_json(
                psql, target_endpoint, _integrity_query(), env, run_dir / "integrity.stderr.log"
            )
            if any(int(value) != 0 for value in integrity.values()):
                raise VerificationError("restored database failed FK/CHECK data integrity reconciliation")

            report = {
                "status": "verified",
                "run_id": args.run_id,
                "source_database": source_name,
                "restore_database": target_name,
                "source_revision": source_revision,
                "restore_revision": target_revision,
                "table_row_counts": source_counts,
                "integrity_counts": integrity,
                "logical_dump_sha256": plain_dump_sha,
                "encrypted_artifact_sha256": artifact_sha,
                "encryption": encryption_mode,
                "storage_wrapper_used": args.storage_upload_wrapper is not None,
                "tls_mode": "verify-full",
                "verified_at": datetime.now(timezone.utc).isoformat(),
                "artifact_disposition": "temporary files removed after process completion",
            }
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0
    except VerificationError as exc:
        print(json.dumps({"status": "refused_or_failed", "reason": str(exc)}), file=sys.stderr)
        return 2
    except Exception as exc:
        # Avoid echoing raw exception/connection strings; detailed client output is kept
        # in private temporary logs where available.
        print(json.dumps({"status": "failed", "exception_type": type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
