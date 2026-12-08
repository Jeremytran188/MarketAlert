from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, LargeBinary,
    Numeric, String, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True), Decimal: Numeric(), dict: JSONB}


class User(Base):
    __tablename__ = "users"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    normalized_email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str]
    role: Mapped[str] = mapped_column(String(12), default="USER")
    status: Mapped[str] = mapped_column(String(12), default="ACTIVE")
    timezone: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=now)
    __table_args__ = (
        CheckConstraint("role IN ('USER', 'ADMIN')", name="user_role"),
        CheckConstraint("status IN ('ACTIVE', 'SUSPENDED')", name="user_status"),
    )


class Session(Base):
    __tablename__ = "sessions"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    hashed_token: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    expires_at: Mapped[datetime] = mapped_column(index=True)
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=now)


class Invite(Base):
    __tablename__ = "invites"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    expires_at: Mapped[datetime] = mapped_column(index=True)
    used_at: Mapped[datetime | None]
    issued_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class PasswordReset(Base):
    __tablename__ = "password_resets"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    expires_at: Mapped[datetime] = mapped_column(index=True)
    used_at: Mapped[datetime | None]


class Destination(Base):
    __tablename__ = "discord_destinations"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    encrypted_webhook: Mapped[bytes | None]
    nonce: Mapped[bytes | None]
    key_version: Mapped[int] = mapped_column(default=1)
    revision: Mapped[int] = mapped_column(default=1)
    status: Mapped[str] = mapped_column(String(12), default="REMOVED")
    last_test_at: Mapped[datetime | None]
    last_test_result: Mapped[str | None]
    next_send_at: Mapped[datetime | None]
    __table_args__ = (
        UniqueConstraint("user_id", "id"),
        CheckConstraint("status IN ('ACTIVE', 'REMOVED')", name="destination_status"),
    )


class Instrument(Base):
    __tablename__ = "instruments"
    provider: Mapped[str] = mapped_column(String(16), primary_key=True)
    market_type: Mapped[str] = mapped_column(String(24), primary_key=True)
    instrument_id: Mapped[str] = mapped_column(String(48), primary_key=True)
    details: Mapped[dict]
    supported_intervals: Mapped[dict]
    status: Mapped[str]
    refreshed_at: Mapped[datetime]


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    destination_id: Mapped[UUID | None]
    stream_key: Mapped[str] = mapped_column(String(140))
    provider: Mapped[str] = mapped_column(String(16))
    market_type: Mapped[str] = mapped_column(String(24))
    instrument_id: Mapped[str] = mapped_column(String(48))
    price_basis: Mapped[str] = mapped_column(String(12))
    candle_alignment: Mapped[str] = mapped_column(String(12))
    timeframe: Mapped[str] = mapped_column(String(8))
    chart_symbol: Mapped[str | None] = mapped_column(String(80))
    target_price: Mapped[Decimal]
    condition: Mapped[str] = mapped_column(String(24))
    frequency: Mapped[str] = mapped_column(String(12))
    label: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(12), default="ACTIVE")
    revision: Mapped[int] = mapped_column(default=1)
    activated_at: Mapped[datetime] = mapped_column(default=now)
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now)
    last_triggered_at: Mapped[datetime | None]
    cursor_open_ms: Mapped[int | None] = mapped_column(BigInteger)
    previous_close: Mapped[Decimal | None]
    __table_args__ = (
        UniqueConstraint("user_id", "id"),
        ForeignKeyConstraint(["user_id", "destination_id"], ["discord_destinations.user_id", "discord_destinations.id"]),
        CheckConstraint("status IN ('ACTIVE', 'PAUSED', 'TRIGGERED', 'DELETED')", name="alert_status"),
        CheckConstraint("condition IN ('CLOSE_ABOVE', 'CLOSE_BELOW', 'CROSSING_UP', 'CROSSING_DOWN')",
                        name="alert_condition"),
        CheckConstraint("frequency IN ('ONCE', 'RECURRING')", name="alert_frequency"),
        CheckConstraint("target_price > 0 AND target_price < 'Infinity'::numeric", name="alert_positive_price"),
        Index("ix_alert_stream_status", "stream_key", "status"),
    )


class StreamState(Base):
    __tablename__ = "stream_state"
    stream_key: Mapped[str] = mapped_column(String(140), primary_key=True)
    status: Mapped[str]
    detail: Mapped[str | None]
    last_open_time_ms: Mapped[int | None] = mapped_column(BigInteger)
    last_close_time_ms: Mapped[int | None] = mapped_column(BigInteger)
    last_close: Mapped[Decimal | None]
    updated_at: Mapped[datetime] = mapped_column(default=now)
    reconnects: Mapped[int] = mapped_column(default=0)
    __table_args__ = (
        CheckConstraint("status IN ('INITIALIZING', 'LIVE', 'DEGRADED', 'OFFLINE')", name="stream_status"),
    )


class Event(Base):
    __tablename__ = "alert_events"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    alert_id: Mapped[UUID]
    alert_revision: Mapped[int]
    snapshot: Mapped[dict]
    previous_close: Mapped[Decimal | None]
    actual_close: Mapped[Decimal]
    candle_open_time_ms: Mapped[int] = mapped_column(BigInteger)
    candle_close_time_ms: Mapped[int] = mapped_column(BigInteger)
    exchange_received_at: Mapped[datetime]
    detected_at: Mapped[datetime] = mapped_column(default=now)
    recovered: Mapped[bool]
    __table_args__ = (
        UniqueConstraint("user_id", "id"),
        UniqueConstraint("alert_id", "alert_revision", "candle_open_time_ms"),
        ForeignKeyConstraint(["user_id", "alert_id"], ["alerts.user_id", "alerts.id"], ondelete="CASCADE"),
        Index("ix_events_owner_time", "user_id", "detected_at"),
        Index("ix_events_retention", "detected_at"),
    )


class Outbox(Base):
    __tablename__ = "notification_outbox"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    event_id: Mapped[UUID] = mapped_column(unique=True)
    destination_id: Mapped[UUID | None]
    destination_revision: Mapped[int | None]
    status: Mapped[str] = mapped_column(String(12), default="PENDING")
    attempt_count: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(default=now)
    lease_until: Mapped[datetime | None]
    lease_token: Mapped[UUID | None]
    last_error: Mapped[str | None]
    discord_message_id: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(default=now)
    delivery_started_at: Mapped[datetime | None]
    delivered_at: Mapped[datetime | None]
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "event_id"], ["alert_events.user_id", "alert_events.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["user_id", "destination_id"], ["discord_destinations.user_id", "discord_destinations.id"]),
        CheckConstraint("status IN ('PENDING', 'SENDING', 'RETRY', 'SENT', 'FAILED', 'CANCELLED')", name="outbox_status"),
        Index("ix_outbox_ready", "status", "next_attempt_at"),
        Index("ix_outbox_owner_status", "user_id", "status"),
    )


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    action: Mapped[str]
    object_type: Mapped[str]
    object_id: Mapped[UUID | None]
    timestamp: Mapped[datetime] = mapped_column(default=now, index=True)


class RateBucket(Base):
    __tablename__ = "rate_buckets"
    key: Mapped[str] = mapped_column(primary_key=True)
    count: Mapped[int]
    expires_at: Mapped[datetime] = mapped_column(index=True)


class WorkerState(Base):
    __tablename__ = "worker_state"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    generation: Mapped[UUID]
    heartbeat_at: Mapped[datetime]
    discord_blocked_until: Mapped[datetime | None]
