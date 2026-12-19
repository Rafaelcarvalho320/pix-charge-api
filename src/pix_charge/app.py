from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from pix_charge import service
from pix_charge.models import Charge, Status, Tenant, now
from pix_charge.observability import (
    Metrics,
    ObservabilityMiddleware,
    configure_logging,
)
from pix_charge.settings import Settings


class ChargeIn(BaseModel):
    cents: int = Field(gt=0, le=100_000_000, examples=[1990])
    reference: str = Field(
        default="",
        max_length=80,
        description="Your own order number. Do not put personal data here.",
    )
    expires_in: int = Field(default=3600, ge=60, le=2_592_000, description="Seconds")


class ChargeOut(BaseModel):
    id: uuid.UUID
    txid: str
    cents: int
    reference: str
    status: Status
    brcode: str
    created_at: datetime
    expires_at: datetime
    closed_at: datetime | None

    @classmethod
    def of(cls, charge: Charge) -> ChargeOut:
        return cls(
            id=charge.id,
            txid=charge.txid,
            cents=charge.cents,
            reference=charge.reference,
            status=charge.status_at(now()),
            brcode=charge.brcode,
            created_at=charge.created_at,
            expires_at=charge.expires_at,
            closed_at=charge.closed_at,
        )


class ChargePage(BaseModel):
    items: list[ChargeOut]
    next_cursor: str | None


bearer = HTTPBearer(auto_error=False, description="The tenant's API key")


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessions() as session:
        yield session


Session = Annotated[AsyncSession, Depends(get_session)]


async def get_tenant(
    session: Session,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Tenant:
    tenant = None
    if credentials is not None:
        tenant = await service.tenant_for(session, credentials.credentials)
    if tenant is None:
        raise HTTPException(
            401, "missing or unknown API key", {"WWW-Authenticate": "Bearer"}
        )
    return tenant


CurrentTenant = Annotated[Tenant, Depends(get_tenant)]
IdempotencyKey = Annotated[
    str, Header(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$")
]


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = create_async_engine(
        settings.database_url.get_secret_value(), pool_pre_ping=True
    )
    metrics = Metrics()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        yield
        await engine.dispose()

    app = FastAPI(title="Pix Charge API", version="0.1.0", lifespan=lifespan)
    app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
    app.state.metrics = metrics
    app.add_middleware(ObservabilityMiddleware, metrics=metrics)

    @app.exception_handler(service.NotFound)
    async def not_found(request: Request, error: service.NotFound) -> JSONResponse:
        return JSONResponse({"detail": "charge not found"}, 404)

    @app.exception_handler(service.Conflict)
    async def conflict(request: Request, error: service.Conflict) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 409)

    @app.exception_handler(service.KeyReused)
    async def key_reused(request: Request, error: service.KeyReused) -> JSONResponse:
        detail = "this Idempotency-Key was used with a different body"
        return JSONResponse({"detail": detail}, 422)

    @app.exception_handler(service.BadCursor)
    async def bad_cursor(request: Request, error: service.BadCursor) -> JSONResponse:
        return JSONResponse({"detail": "invalid cursor"}, 422)

    @app.post("/v1/charges", status_code=201, tags=["charges"])
    async def create_charge(
        body: ChargeIn,
        response: Response,
        session: Session,
        tenant: CurrentTenant,
        idempotency_key: IdempotencyKey,
    ) -> ChargeOut:
        """Repeating the call with the same key returns the same charge."""
        charge, replayed = await service.create_charge(
            session, tenant, idempotency_key=idempotency_key, **body.model_dump()
        )
        response.headers["Idempotent-Replayed"] = str(replayed).lower()
        metrics.charges.labels("replayed" if replayed else "created").inc()
        return ChargeOut.of(charge)

    @app.get("/v1/charges", tags=["charges"])
    async def list_charges(
        session: Session,
        tenant: CurrentTenant,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        cursor: Annotated[str | None, Query(max_length=200)] = None,
    ) -> ChargePage:
        charges, following = await service.list_charges(
            session, tenant, limit=limit, cursor=cursor
        )
        return ChargePage(
            items=[ChargeOut.of(charge) for charge in charges], next_cursor=following
        )

    @app.get("/v1/charges/{charge_id}", tags=["charges"])
    async def get_charge(
        charge_id: uuid.UUID, session: Session, tenant: CurrentTenant
    ) -> ChargeOut:
        return ChargeOut.of(await service.get_charge(session, tenant, charge_id))

    @app.post("/v1/charges/{charge_id}/cancel", tags=["charges"])
    async def cancel_charge(
        charge_id: uuid.UUID, session: Session, tenant: CurrentTenant
    ) -> ChargeOut:
        charge = await service.close_charge(
            session, tenant, charge_id, Status.CANCELLED
        )
        metrics.charges.labels("cancelled").inc()
        return ChargeOut.of(charge)

    if settings.sandbox:

        @app.post("/v1/charges/{charge_id}/simulate-payment", tags=["sandbox"])
        async def simulate_payment(
            charge_id: uuid.UUID, session: Session, tenant: CurrentTenant
        ) -> ChargeOut:
            """Mark as paid without any payment. Absent when SANDBOX is false."""
            charge = await service.close_charge(session, tenant, charge_id, Status.PAID)
            metrics.charges.labels("paid").inc()
            return ChargeOut.of(charge)

    @app.get("/health/live", tags=["operations"])
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", tags=["operations"])
    async def ready(session: Session) -> dict[str, str]:
        try:
            await session.execute(text("SELECT 1"))
        except (SQLAlchemyError, OSError) as error:
            raise HTTPException(503, "database unavailable") from error
        return {"status": "ok"}

    @app.get("/metrics", include_in_schema=False)
    async def read_metrics() -> Response:
        return Response(
            generate_latest(metrics.registry), media_type=CONTENT_TYPE_LATEST
        )

    return app
