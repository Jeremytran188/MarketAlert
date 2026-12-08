from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Request, Response
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from ..config import settings
from ..db import notify
from ..models import Alert, Destination, Invite, Outbox, PasswordReset, Session, User, now
from ..schemas import (ConfirmPassword, Credentials, EmailBody, InviteBody, PasswordChange,
                       Preferences, Registration, ResetConfirm, UserStatus)
from ..security import (COOKIE, Admin, Auth, Db, audit, clear_cookie, client_ip, csrf, digest, hash_password,
                        issue_session, limit, problem, token, verify_password)


router = APIRouter()


def account(user, raw):
    return {"id": user.id, "email": user.normalized_email, "role": user.role,
            "timezone": user.timezone, "csrf_token": csrf(raw),
            "max_active_alerts": settings().max_active_alerts_per_user,
            "history_days": settings().history_days}


@router.post("/auth/register", status_code=201)
async def register(body: Registration, request: Request, response: Response, db: Db):
    await limit("registration", client_ip(request), 10, 300)
    encoded = await hash_password(body.password.get_secret_value())
    invite = await db.scalar(select(Invite).where(
        Invite.token_hash == digest(body.invite.get_secret_value()), Invite.used_at.is_(None),
        Invite.expires_at > now()).with_for_update())
    if invite is None:
        raise problem(422, "invalid_registration", "Registration could not be completed. Check your invite.")
    user = User(normalized_email=body.email, password_hash=encoded, timezone=settings().display_timezone)
    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        raise problem(422, "invalid_registration", "Registration could not be completed. Check your invite.") from None
    invite.used_at = now()
    audit(db, user.id, "registration", "account", user.id)
    return account(user, issue_session(db, user, response))


@router.post("/auth/login")
async def login(body: Credentials, request: Request, response: Response, db: Db):
    await limit("login_ip", client_ip(request), 20, 300)
    await limit("login_account", body.email, 7, 300)
    user = await db.scalar(select(User).where(User.normalized_email == body.email))
    encoded = user.password_hash if user else request.app.state.dummy_password
    success = await verify_password(encoded, body.password.get_secret_value())
    if not success or user is None or user.status != "ACTIVE":
        raise problem(401, "invalid_credentials", "The email or password is incorrect.")
    current = await db.scalar(select(User).where(User.id == user.id).with_for_update()
                              .execution_options(populate_existing=True))
    if current is None or current.status != "ACTIVE" or current.password_hash != encoded:
        raise problem(401, "invalid_credentials", "The email or password is incorrect.")
    old_cookie = request.cookies.get(COOKIE)
    if old_cookie and len(old_cookie) <= 128:
        await db.execute(update(Session).where(Session.hashed_token == digest(old_cookie),
                                               Session.user_id == user.id).values(revoked_at=now()))
    return account(user, issue_session(db, user, response))


@router.post("/auth/logout")
async def logout(response: Response, context: Auth):
    context[1].revoked_at = now()
    clear_cookie(response)
    return {"ok": True}


@router.get("/me")
async def me(context: Auth):
    return account(context[0], context[2])


@router.patch("/me")
async def preferences(body: Preferences, context: Auth):
    context[0].timezone = body.timezone
    return account(context[0], context[2])


async def check_password(user, raw):
    await limit("password_confirm", user.id, 6, 300)
    if not await verify_password(user.password_hash, raw):
        raise problem(403, "invalid_password", "The current password is incorrect.")


@router.post("/auth/change-password")
async def change_password(body: PasswordChange, context: Auth, db: Db):
    user, session, _ = context
    await check_password(user, body.current_password.get_secret_value())
    user.password_hash = await hash_password(body.new_password.get_secret_value())
    await db.execute(update(Session).where(Session.user_id == user.id, Session.id != session.id,
                                           Session.revoked_at.is_(None)).values(revoked_at=now()))
    await db.execute(update(PasswordReset).where(PasswordReset.user_id == user.id,
                                                 PasswordReset.used_at.is_(None)).values(used_at=now()))
    audit(db, user.id, "password_changed", "account", user.id)
    return {"ok": True}


@router.post("/auth/reset/request")
async def reset_request(body: EmailBody, request: Request):
    await limit("reset_request", client_ip(request), 8, 300)
    return {"message": "Contact your operator to verify your identity and request a one-use reset code."}


@router.post("/auth/reset/confirm")
async def reset_confirm(body: ResetConfirm, request: Request, db: Db):
    await limit("reset_confirm", client_ip(request), 10, 300)
    key = digest(body.token.get_secret_value())
    record = await db.scalar(select(PasswordReset).where(PasswordReset.token_hash == key))
    if record:
        user = await db.scalar(select(User).where(User.id == record.user_id, User.status == "ACTIVE").with_for_update())
        if user:
            record = await db.scalar(select(PasswordReset).where(
                PasswordReset.id == record.id, PasswordReset.used_at.is_(None),
                PasswordReset.expires_at > now()).with_for_update())
            if record:
                user.password_hash = await hash_password(body.password.get_secret_value())
                await db.execute(update(Session).where(Session.user_id == user.id,
                                                       Session.revoked_at.is_(None)).values(revoked_at=now()))
                await db.execute(update(PasswordReset).where(PasswordReset.user_id == user.id,
                                                             PasswordReset.used_at.is_(None)).values(used_at=now()))
                audit(db, user.id, "password_reset", "account", user.id)
                return {"ok": True}
    raise problem(422, "invalid_reset", "This reset code is invalid or expired.")


@router.delete("/me")
async def delete_account(body: ConfirmPassword, response: Response, context: Auth, db: Db):
    user = context[0]
    await check_password(user, body.password.get_secret_value())
    await db.scalar(select(Destination.id).where(Destination.user_id == user.id).with_for_update())
    await db.execute(delete(Outbox).where(Outbox.user_id == user.id))
    await db.delete(user)
    await notify(db)
    clear_cookie(response)
    return {"ok": True}


@router.post("/admin/invites", status_code=201)
async def create_invite(body: InviteBody, admin: Admin, db: Db):
    await limit("invite", admin.id, 15, 3600)
    raw = token()
    invite = Invite(token_hash=digest(raw), expires_at=now() + timedelta(hours=body.hours), issued_by=admin.id)
    db.add(invite)
    await db.flush()
    audit(db, admin.id, "invite_created", "invite", invite.id)
    return {"invite": raw, "expires_at": invite.expires_at}


@router.get("/admin/users")
async def users(admin: Admin, db: Db, offset: int = 0):
    rows = (await db.scalars(select(User).order_by(User.created_at, User.id).offset(max(0, offset)).limit(100))).all()
    return [{"id": user.id, "email": user.normalized_email, "role": user.role, "status": user.status} for user in rows]


@router.patch("/admin/users/{user_id}")
async def user_status(user_id: UUID, body: UserStatus, admin: Admin, db: Db):
    user = await db.scalar(select(User).where(User.id == user_id, User.role == "USER").with_for_update(key_share=True))
    if user is None:
        raise problem(404, "user_not_found", "Account not found.")
    if body.status == "SUSPENDED":
        user.status = "SUSPENDED"
        await db.execute(update(Session).where(Session.user_id == user.id,
                                               Session.revoked_at.is_(None)).values(revoked_at=now()))
        await db.execute(update(Alert).where(Alert.user_id == user.id, Alert.status == "ACTIVE")
                         .values(status="PAUSED", updated_at=now()))
        await db.execute(update(Outbox).where(Outbox.user_id == user.id,
                                              Outbox.status.in_(["PENDING", "RETRY", "SENDING"]))
                         .values(status="CANCELLED", last_error="Account suspended.", lease_until=None, lease_token=None))
    else:
        user.status = "ACTIVE"
    audit(db, admin.id, f"account_{user.status.lower()}", "account", user.id)
    await notify(db)
    return {"status": user.status}
