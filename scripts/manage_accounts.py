#!/usr/bin/env python3
"""Manage accounts offline against the migrated database in DATABASE_URL."""

import argparse
import asyncio
from getpass import GetPassWarning, getpass
import os
from pathlib import Path
import sys
import warnings

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


class AccountOperationError(Exception):
    pass


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("create", "set-status", "reset-password", "set-role"):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument("--email", required=True)
        if name in ("create", "set-role"):
            command.add_argument("--role", choices=("learner", "admin", "developer"), required=True)
        if name == "set-status":
            command.add_argument("--status", choices=("ACTIVE", "INACTIVE"), required=True)
        if name == "create":
            source = command.add_mutually_exclusive_group()
            source.add_argument("--password-env", metavar="ENV_VAR")
            source.add_argument("--password-stdin", action="store_true")
        if name == "reset-password":
            command.add_argument("--password-stdin", action="store_true", required=True)
    return parser.parse_args()


def read_password(args):
    if getattr(args, "password_env", None):
        password = os.environ.get(args.password_env)
        if password is None:
            raise AccountOperationError("Password environment variable is unset.")
        return password
    if args.password_stdin:
        return sys.stdin.readline(1026).removesuffix("\n")
    if not sys.stdin.isatty():
        raise AccountOperationError("Use --password-stdin or --password-env when running without a terminal.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        return getpass("Password: ")


async def manage(args):
    from app.api.auth_routes import Credentials, RegisterCredentials
    from app.core.auth import hash_password
    from app.core.database import async_session_factory, engine
    from app.models.schema import Account, AdminAuditLog, Candidate, StudyEntitlement

    try:
        email = Credentials.normalize_email(args.email)
        details = {}
        changes = {}
        if args.command in ("create", "reset-password"):
            credentials = RegisterCredentials(email=email, password=read_password(args))
            changes["password_hash"] = hash_password(credentials.password)
        if args.command in ("create", "set-role"):
            details["role"] = args.role
        if args.command == "set-status":
            details["status"] = args.status
        changes.update(details)

        async with async_session_factory.begin() as db:
            account_id = await db.scalar(select(Account.id).where(Account.email == email))
            if args.command == "create":
                if account_id is not None:
                    raise AccountOperationError("Email is already registered.")
                account = Account(email=email, **changes)
                db.add(account)
                await db.flush()
                account_id = account.id
                if account.role == "learner":
                    db.add_all([
                        Candidate(external_id=f"acct-{account_id}", account_id=account_id),
                        StudyEntitlement(account_id=account_id),
                    ])
            else:
                if account_id is None:
                    raise AccountOperationError("Account not found.")
                if args.command != "set-status" or args.status == "INACTIVE":
                    changes["token_version"] = Account.token_version + 1
                result = await db.execute(update(Account).where(Account.id == account_id).values(**changes))
                if result.rowcount != 1:
                    raise AccountOperationError("Account not found.")
                if args.command == "set-role" and args.role == "learner":
                    has_cand = await db.scalar(select(Candidate.id).where(Candidate.account_id == account_id))
                    if has_cand is None:
                        db.add(Candidate(external_id=f"acct-{account_id}", account_id=account_id))
                    has_ent = await db.scalar(select(StudyEntitlement.account_id).where(StudyEntitlement.account_id == account_id))
                    if has_ent is None:
                        db.add(StudyEntitlement(account_id=account_id))
            db.add(AdminAuditLog(
                actor_role="operator_cli", action=args.command,
                target_account_id=account_id, details_json=details,
            ))
    finally:
        await engine.dispose()


def main():
    from pydantic import ValidationError

    args = parse_args()
    try:
        if not os.environ.get("DATABASE_URL"):
            raise AccountOperationError("Set DATABASE_URL to the migrated account database.")
        asyncio.run(manage(args))
    except ValidationError:
        print("Password must contain 8 to 1024 valid characters.", file=sys.stderr)
        return 1
    except AccountOperationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (ValueError, EOFError, GetPassWarning, RuntimeError, SQLAlchemyError):
        print("Account operation failed. Check the input and database configuration.", file=sys.stderr)
        return 1
    print("Account operation completed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
