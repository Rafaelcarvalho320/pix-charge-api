"""The rules of a charge. Every function takes the tenant, and filters by it."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import secrets
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from pix_charge.brcode import static_brcode
from pix_charge.models import Charge, Status, Tenant, now


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class KeyReused(Exception):
    """The same Idempotency-Key arrived with a different body."""


class BadCursor(ValueError):
    pass


def hash_api_key(api_key: str) -> str:
    # A fast hash is right here: the key is 256 random bits, not a password
    # somebody chose, so there is no dictionary to slow down.
    return hashlib.sha256(api_key.encode()).hexdigest()


async def create_tenant(
    session: AsyncSession, *, name: str, city: str, pix_key: str
) -> tuple[Tenant, str]:
    """Return the tenant and its API key, which cannot be read again later."""
    static_brcode(key=pix_key, name=name, city=city, cents=None)  # validates
    api_key = f"pca_{secrets.token_urlsafe(32)}"
    tenant = Tenant(
        name=name, city=city, pix_key=pix_key, api_key_hash=hash_api_key(api_key)
    )
    session.add(tenant)
    await session.commit()
    return tenant, api_key


async def tenant_for(session: AsyncSession, api_key: str) -> Tenant | None:
    return await session.scalar(
        select(Tenant).where(Tenant.api_key_hash == hash_api_key(api_key))
    )


async def create_charge(
    session: AsyncSession,
    tenant: Tenant,
    *,
    idempotency_key: str,
    cents: int,
    reference: str,
    expires_in: int,
) -> tuple[Charge, bool]:
    """Return the charge, and whether it already existed."""
    body = json.dumps([cents, reference, expires_in])
    request_hash = hashlib.sha256(body.encode()).hexdigest()
    tenant_id = tenant.id
    created = now()
    txid = secrets.token_hex(12)
    charge = Charge(
        tenant_id=tenant_id,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        txid=txid,
        cents=cents,
        reference=reference,
        brcode=static_brcode(
            key=tenant.pix_key,
            name=tenant.name,
            city=tenant.city,
            cents=cents,
            txid=txid,
        ),
        created_at=created,
        expires_at=created + timedelta(seconds=expires_in),
    )
    session.add(charge)
    try:
        await session.commit()
        return charge, False
    except IntegrityError:
        await session.rollback()
    existing = await session.scalar(
        select(Charge).where(
            Charge.tenant_id == tenant_id, Charge.idempotency_key == idempotency_key
        )
    )
    if existing is None:
        raise Conflict("the charge could not be created; try again")
    if existing.request_hash != request_hash:
        raise KeyReused
    return existing, True


async def get_charge(
    session: AsyncSession, tenant: Tenant, charge_id: uuid.UUID
) -> Charge:
    charge = await session.scalar(
        select(Charge).where(Charge.id == charge_id, Charge.tenant_id == tenant.id)
    )
    if charge is None:
        # Another tenant's charge gets the same answer as one that never was.
        raise NotFound
    return charge


def encode_cursor(charge: Charge) -> str:
    raw = f"{charge.created_at.isoformat()}|{charge.id}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        moment, charge_id = raw.split("|")
        parsed = datetime.fromisoformat(moment)
        if parsed.tzinfo is None:
            raise BadCursor
        return parsed, uuid.UUID(charge_id)
    except (ValueError, binascii.Error) as error:
        raise BadCursor from error


async def list_charges(
    session: AsyncSession, tenant: Tenant, *, limit: int, cursor: str | None
) -> tuple[Sequence[Charge], str | None]:
    """Newest first, by position rather than OFFSET: a charge created while
    somebody pages neither repeats nor hides another one."""
    query = (
        select(Charge)
        .where(Charge.tenant_id == tenant.id)
        .order_by(Charge.created_at.desc(), Charge.id.desc())
        .limit(limit + 1)
    )
    if cursor is not None:
        query = query.where(
            tuple_(Charge.created_at, Charge.id) < tuple_(*decode_cursor(cursor))
        )
    found = (await session.scalars(query)).all()
    page = found[:limit]
    return page, encode_cursor(page[-1]) if len(found) > limit else None


async def close_charge(
    session: AsyncSession, tenant: Tenant, charge_id: uuid.UUID, status: Status
) -> Charge:
    """Pay or cancel. The condition lives in the UPDATE, so of two simultaneous
    attempts the database lets exactly one through."""
    moment = now()
    result = await session.execute(
        update(Charge)
        .where(
            Charge.id == charge_id,
            Charge.tenant_id == tenant.id,
            Charge.status == Status.PENDING.value,
            Charge.expires_at > moment,
        )
        .values(status=status.value, closed_at=moment)
        .returning(Charge.id)
        .execution_options(synchronize_session=False)
    )
    changed = result.scalar_one_or_none() is not None
    tenant_id = tenant.id
    await session.commit()
    charge = await session.scalar(
        select(Charge)
        .where(Charge.id == charge_id, Charge.tenant_id == tenant_id)
        .execution_options(populate_existing=True)
    )
    if charge is None:
        raise NotFound
    if not changed:
        raise Conflict(f"the charge is already {charge.status_at(moment).value}")
    return charge
