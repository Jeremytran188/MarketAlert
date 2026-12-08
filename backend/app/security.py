import asyncio
import base64
import binascii
from datetime import timedelta
from functools import lru_cache
from hashlib import sha256
import hmac
import os
import re
import secrets
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from .config import settings
from .db import auxiliary_sessions, sessions
from .models import AuditLog, RateBucket, Session, User, now


COOKIE = "marketalert_session"
COOKIE_PATH = "/api/v1"
SESSION_AGE = 7 * 24 * 60 * 60
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
WEBHOOK = re.compile(r"https://discord\.com/api/webhooks/([0-9]{17,22})/([A-Za-z0-9_-]{30,180})", re.ASCII)
PASSWORDS = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
HASH_CONCURRENCY = asyncio.Semaphore(4)


def problem(status: int, code: str, message: str):
    return HTTPException(status, detail={"code": code, "message": message})


def token():
    return secrets.token_urlsafe(32)


def digest(value: str) -> bytes:
    return sha256(value.encode()).digest()


def csrf(raw: str) -> str:
    return sha256(b"csrf\0" + raw.encode()).hexdigest()


def canonical_webhook(raw: str) -> str:
    match = WEBHOOK.fullmatch(raw)
    if match is None:
        raise problem(422, "invalid_webhook", "Enter an HTTPS Discord incoming webhook URL.")
    return f"https://discord.com/api/webhooks/{match[1]}/{match[2]}"


@lru_cache
def encryption_keys():
    raw = settings().webhook_encryption_key_file.read_text(encoding="utf-8").strip()
    try:
        entries = [line.split(":", 1) if ":" in line else (str(settings().webhook_key_version), line)
                   for line in raw.splitlines() if line]
        keys = {int(version): AESGCM(base64.b64decode(value, validate=True)) for version, value in entries}
        if not all(len(base64.b64decode(value, validate=True)) == 32 for _, value in entries):
            raise ValueError
        if settings().webhook_key_version not in keys or len(keys) != len(entries):
            raise ValueError
    except (ValueError, binascii.Error):
        raise RuntimeError("Invalid webhook encryption key file") from None
    return keys


def aad(destination):
    return f"marketalert:{destination.user_id}:{destination.id}:{destination.revision}:{destination.key_version}".encode()


def encrypt(destination, url):
    destination.key_version = settings().webhook_key_version
    destination.nonce = os.urandom(12)
    destination.encrypted_webhook = encryption_keys()[destination.key_version].encrypt(
        destination.nonce, url.encode(), aad(destination))


def decrypt(destination):
    url = encryption_keys()[destination.key_version].decrypt(
        destination.nonce, destination.encrypted_webhook, aad(destination)).decode()
    return canonical_webhook(url)


async def hash_password(password):
    async with HASH_CONCURRENCY:
        return await asyncio.to_thread(PASSWORDS.hash, password)


async def verify_password(encoded, password):
    async with HASH_CONCURRENCY:
        try:
            return await asyncio.to_thread(PASSWORDS.verify, encoded, password)
        except VerificationError:
            return False


async def db_session():
    async with sessions().begin() as db:
        yield db


Db = Annotated[object, Depends(db_session, scope="function")]


async def auth(request: Request, db: Db):
    raw = request.cookies.get(COOKIE)
    if not raw or len(raw) > 128:
        raise problem(401, "session_required", "Sign in to continue.")
    query = (select(User, Session).join(Session, Session.user_id == User.id)
             .where(Session.hashed_token == digest(raw), Session.revoked_at.is_(None),
                    Session.expires_at > now(), User.status == "ACTIVE"))
    if request.method in UNSAFE:
        supplied = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(csrf(raw).encode(), supplied.encode()):
            raise problem(403, "csrf", "Refresh the page to renew your security token.")
        # User mutations serialize with suspension, account deletion and password changes.
        deleting_account = request.method == "DELETE" and request.url.path == "/api/v1/me"
        query = query.with_for_update(of=User, key_share=not deleting_account)
    row = (await db.execute(query)).one_or_none()
    if not row:
        raise problem(401, "session_required", "Sign in to continue.")
    return row[0], row[1], raw


Auth = Annotated[tuple, Depends(auth)]


async def require_admin(context: Auth):
    if context[0].role != "ADMIN":
        raise problem(403, "admin_required", "This action requires an administrator.")
    return context[0]


Admin = Annotated[User, Depends(require_admin)]


def issue_session(db, user, response):
    raw = token()
    db.add(Session(user_id=user.id, hashed_token=digest(raw), expires_at=now() + timedelta(seconds=SESSION_AGE)))
    response.set_cookie(COOKIE, raw, max_age=SESSION_AGE, path=COOKIE_PATH,
                        secure=settings().secure_cookies, httponly=True, samesite="lax")
    return raw


def clear_cookie(response):
    response.delete_cookie(COOKIE, path=COOKIE_PATH, secure=settings().secure_cookies, httponly=True, samesite="lax")


async def limit(scope: str, identifier, cap: int, period: int = 60):
    instant = now()
    epoch = int(instant.timestamp())
    key = f"{scope}:{digest(str(identifier)).hex()}:{epoch // period}"
    stmt = insert(RateBucket).values(key=key, count=1, expires_at=instant + timedelta(seconds=period))
    stmt = stmt.on_conflict_do_update(index_elements=["key"], set_={"count": RateBucket.count + 1},
                                     where=RateBucket.count < cap).returning(RateBucket.count)
    async with auxiliary_sessions().begin() as db:
        outcome = await db.scalar(stmt)
    if outcome is None:
        raise problem(429, "rate_limited", "Too many requests. Please try again later.")


def client_ip(request):
    return request.client.host if request.client else "unknown"


def audit(db, owner, action, object_type, object_id=None):
    db.add(AuditLog(actor_id=owner, action=action, object_type=object_type, object_id=object_id))
