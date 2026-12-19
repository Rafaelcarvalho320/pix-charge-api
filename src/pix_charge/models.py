from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class UTCDateTime(TypeDecorator[datetime]):
    """Aware datetimes on every database: SQLite gives them back without a zone."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value: Any, dialect: Any) -> datetime | None:
        if value is None:
            return None
        aware: datetime = value if value.tzinfo else value.replace(tzinfo=UTC)
        return aware


def now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Status(enum.StrEnum):
    PENDING = "pending"
    PAID = "paid"
    CANCELLED = "cancelled"
    # Never stored: a pending charge past its time is reported as expired, so
    # no background job can be late in saying so.
    EXPIRED = "expired"


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(25))
    city: Mapped[str] = mapped_column(String(15))
    pix_key: Mapped[str] = mapped_column(String(77))
    api_key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)


class Charge(Base):
    __tablename__ = "charges"
    __table_args__ = (
        # Idempotency is a constraint, not a lookup: two requests arriving at
        # the same instant both find nothing, and only one can insert.
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_charge_idempotency"),
        Index("ix_charge_page", "tenant_id", "created_at", "id"),
        CheckConstraint("cents > 0", name="ck_charge_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    idempotency_key: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    txid: Mapped[str] = mapped_column(String(25), unique=True)
    cents: Mapped[int] = mapped_column(BigInteger)
    reference: Mapped[str] = mapped_column(String(80), default="")
    brcode: Mapped[str] = mapped_column(String(400))
    status: Mapped[str] = mapped_column(String(12), default=Status.PENDING.value)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    def status_at(self, moment: datetime) -> Status:
        if self.status == Status.PENDING and self.expires_at <= moment:
            return Status.EXPIRED
        return Status(self.status)
