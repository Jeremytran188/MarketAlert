import argparse
import asyncio
import base64
from datetime import timedelta
from getpass import getpass
import secrets

from sqlalchemy import select, update

from .config import settings
from .db import advisory_transaction_lock, sessions
from .models import PasswordReset, User, now
from .schemas import normalize_email
from .security import audit, digest, hash_password, token


async def create_admin(email, password):
    encoded = await hash_password(password)
    async with sessions().begin() as db:
        await advisory_transaction_lock(db, "marketalert:admin-creation")
        if await db.scalar(select(User.id).where(User.normalized_email == email)):
            raise SystemExit("An account with this email already exists.")
        user = User(normalized_email=email, password_hash=encoded, role="ADMIN", timezone=settings().display_timezone)
        db.add(user)
        await db.flush()
        audit(db, user.id, "admin_created", "account", user.id)
    print("Administrator account created.")


async def reset(email):
    raw = token()
    async with sessions().begin() as db:
        user = await db.scalar(select(User).where(User.normalized_email == email,
                                                  User.status == "ACTIVE").with_for_update())
        if not user:
            raise SystemExit("Active account not found.")
        await db.execute(update(PasswordReset).where(PasswordReset.user_id == user.id,
                                                     PasswordReset.used_at.is_(None)).values(used_at=now()))
        db.add(PasswordReset(user_id=user.id, token_hash=digest(raw), expires_at=now() + timedelta(minutes=30)))
        audit(db, user.id, "operator_reset_issued", "account", user.id)
    print(raw)


def main():
    parser = argparse.ArgumentParser(description="MarketAlert operator commands")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("generate-key")
    subcommands.add_parser("create-admin").add_argument("email")
    subcommands.add_parser("issue-reset").add_argument("email")
    args = parser.parse_args()
    if args.command == "generate-key":
        print(base64.b64encode(secrets.token_bytes(32)).decode())
        return
    try:
        email = normalize_email(args.email)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    if args.command == "issue-reset":
        asyncio.run(reset(email))
        return
    password = getpass("Administrator password (12–128 characters): ")
    if not 12 <= len(password) <= 128 or password != getpass("Confirm password: "):
        raise SystemExit("Check the password length and confirmation.")
    asyncio.run(create_admin(email, password))


if __name__ == "__main__":
    main()
