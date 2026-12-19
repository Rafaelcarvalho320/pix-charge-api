from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import update

from pix_charge import service
from pix_charge.app import create_app
from pix_charge.models import Charge, now
from pix_charge.settings import Settings

ANA = {"name": "Loja da Ana", "city": "Belém", "pix_key": "ana@example.com"}
BIA = {"name": "Loja da Bia", "city": "Recife", "pix_key": "bia@example.com"}


@dataclass
class World:
    app: FastAPI
    http: AsyncClient
    ana: dict[str, str]
    bia: dict[str, str]

    async def charge(
        self, key: str | None = None, who: dict[str, str] | None = None, **body: Any
    ) -> Response:
        headers = {**(who or self.ana), "Idempotency-Key": key or uuid.uuid4().hex}
        return await self.http.post(
            "/v1/charges", json={"cents": 1990, **body}, headers=headers
        )


@asynccontextmanager
async def running(settings: Settings) -> AsyncIterator[World]:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with app.state.sessions() as session:
            _, ana = await service.create_tenant(session, **ANA)
            _, bia = await service.create_tenant(session, **BIA)
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            yield World(
                app,
                http,
                {"Authorization": f"Bearer {ana}"},
                {"Authorization": f"Bearer {bia}"},
            )


@pytest.fixture
def run(settings: Settings) -> Callable[[Callable[[World], Awaitable[None]]], None]:
    def runner(scenario: Callable[[World], Awaitable[None]]) -> None:
        async def main() -> None:
            async with running(settings) as world:
                await scenario(world)

        asyncio.run(main())

    return runner


def test_create_and_read(run: Any) -> None:
    async def scenario(world: World) -> None:
        created = await world.charge(reference="pedido-1")
        assert created.status_code == 201
        body = created.json()
        assert body["status"] == "pending"
        assert "540519.90" in body["brcode"]
        assert body["txid"] in body["brcode"]
        read = await world.http.get(f"/v1/charges/{body['id']}", headers=world.ana)
        assert read.json() == body

    run(scenario)


def test_same_key_returns_the_same_charge(run: Any) -> None:
    async def scenario(world: World) -> None:
        first = await world.charge("order-0001")
        again = await world.charge("order-0001")
        assert again.json() == first.json()
        assert first.headers["Idempotent-Replayed"] == "false"
        assert again.headers["Idempotent-Replayed"] == "true"
        changed = await world.charge("order-0001", cents=5)
        assert changed.status_code == 422

    run(scenario)


def test_simultaneous_retries_create_one_charge(run: Any) -> None:
    async def scenario(world: World) -> None:
        answers = await asyncio.gather(*(world.charge("order-0001") for _ in range(8)))
        assert {answer.status_code for answer in answers} == {201}
        assert len({answer.json()["id"] for answer in answers}) == 1

    run(scenario)


def test_idempotency_keys_belong_to_a_tenant(run: Any) -> None:
    async def scenario(world: World) -> None:
        ana = await world.charge("order-0001", world.ana)
        bia = await world.charge("order-0001", world.bia, cents=7)
        assert bia.status_code == 201
        assert bia.json()["id"] != ana.json()["id"]

    run(scenario)


def test_a_tenant_cannot_reach_another_ones_charge(run: Any) -> None:
    async def scenario(world: World) -> None:
        path = f"/v1/charges/{(await world.charge()).json()['id']}"
        for method, suffix in (
            ("GET", ""),
            ("POST", "/cancel"),
            ("POST", "/simulate-payment"),
        ):
            answer = await world.http.request(method, path + suffix, headers=world.bia)
            assert answer.status_code == 404
            assert answer.json() == {"detail": "charge not found"}
        listed = await world.http.get("/v1/charges", headers=world.bia)
        assert listed.json()["items"] == []
        mine = await world.http.get(path, headers=world.ana)
        assert mine.json()["status"] == "pending"

    run(scenario)


def test_every_charge_route_requires_a_key(run: Any) -> None:
    async def scenario(world: World) -> None:
        checked = 0
        for path, methods in world.app.openapi()["paths"].items():
            if not path.startswith("/v1/"):
                continue
            url = path.replace("{charge_id}", str(uuid.uuid4()))
            for method in methods:
                for headers in ({}, {"Authorization": "Bearer pca_wrong"}):
                    headers["Idempotency-Key"] = "order-0001"
                    answer = await world.http.request(
                        method, url, headers=headers, json={"cents": 1}
                    )
                    assert answer.status_code == 401, (method, path)
                    checked += 1
        assert checked == 10

    run(scenario)


def test_paid_and_cancelled_are_final(run: Any) -> None:
    async def scenario(world: World) -> None:
        path = f"/v1/charges/{(await world.charge()).json()['id']}"
        attempts = await asyncio.gather(
            *(
                world.http.post(f"{path}/{action}", headers=world.ana)
                for action in ("simulate-payment", "cancel") * 3
            )
        )
        assert sorted(a.status_code for a in attempts) == [200, 409, 409, 409, 409, 409]
        final = (await world.http.get(path, headers=world.ana)).json()
        assert final["status"] in ("paid", "cancelled")
        assert final["closed_at"]

    run(scenario)


def test_expired_charge_cannot_be_paid(run: Any) -> None:
    async def scenario(world: World) -> None:
        path = f"/v1/charges/{(await world.charge()).json()['id']}"
        async with world.app.state.sessions() as session:
            past = now() - timedelta(seconds=1)
            await session.execute(update(Charge).values(expires_at=past))
            await session.commit()
        read = await world.http.get(path, headers=world.ana)
        assert read.json()["status"] == "expired"
        paid = await world.http.post(f"{path}/simulate-payment", headers=world.ana)
        assert paid.status_code == 409
        assert "expired" in paid.json()["detail"]

    run(scenario)


def test_pages_neither_repeat_nor_skip_while_charges_arrive(run: Any) -> None:
    async def scenario(world: World) -> None:
        expected = [(await world.charge()).json()["id"] for _ in range(5)][::-1]
        seen: list[str] = []
        params: dict[str, Any] = {"limit": 2}
        while True:
            answer = await world.http.get(
                "/v1/charges", params=params, headers=world.ana
            )
            page = answer.json()
            seen += [item["id"] for item in page["items"]]
            await world.charge()  # arrives in the middle of the paging
            if page["next_cursor"] is None:
                break
            params["cursor"] = page["next_cursor"]
        assert seen == expected
        params["cursor"] = "bm90LWEtY3Vyc29y"
        bad = await world.http.get("/v1/charges", params=params, headers=world.ana)
        assert bad.status_code == 422

    run(scenario)


@pytest.mark.parametrize("cents", [0, -1, 1.5, "abc", 100_000_001])
def test_bad_amounts(run: Any, cents: Any) -> None:
    async def scenario(world: World) -> None:
        assert (await world.charge(cents=cents)).status_code == 422

    run(scenario)


def test_payment_route_does_not_exist_outside_the_sandbox() -> None:
    url = "sqlite+aiosqlite:///unused.db"
    assert not [
        path
        for path in create_app(Settings(database_url=url)).openapi()["paths"]
        if "simulate" in path
    ]


def test_metrics_use_templates_and_logs_hold_no_secret(run: Any, caplog: Any) -> None:
    async def scenario(world: World) -> None:
        logger = logging.getLogger("pix_charge")
        logger.addHandler(caplog.handler)
        created = await world.charge("order-0001")
        charge_id = created.json()["id"]
        await world.http.get(
            f"/v1/charges/{charge_id}",
            headers={**world.ana, "X-Request-ID": "trace-1"},
        )
        forged = await world.http.get(
            "/health/live", headers={"X-Request-ID": 'x" level="error'}
        )
        assert len(forged.headers["X-Request-ID"]) == 32
        logger.removeHandler(caplog.handler)

        metrics = (await world.http.get("/metrics")).text
        assert 'route="/v1/charges/{charge_id}",status="200"' in metrics
        assert 'pix_charges_total{event="created"} 1.0' in metrics
        logged = json.dumps([record.fields for record in caplog.records])
        assert "trace-1" in logged
        for secret in (charge_id, "pca_", "example.com", "order-0001"):
            assert secret not in metrics
            assert secret not in logged

    run(scenario)


def test_readiness_checks_the_database(run: Any) -> None:
    async def scenario(world: World) -> None:
        assert (await world.http.get("/health/ready")).status_code == 200

    run(scenario)


def test_not_ready_without_a_database() -> None:
    async def scenario() -> None:
        url = "postgresql+asyncpg://nobody:x@127.0.0.1:1/none"
        app = create_app(Settings(database_url=url))
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            assert (await http.get("/health/live")).status_code == 200
            assert (await http.get("/health/ready")).status_code == 503

    asyncio.run(scenario())
