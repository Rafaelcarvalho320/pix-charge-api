"""`pix-charge-admin create-tenant`: there is no HTTP route that creates tenants."""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from pix_charge.service import create_tenant
from pix_charge.settings import Settings


async def _create(name: str, city: str, pix_key: str) -> None:
    engine = create_async_engine(Settings().database_url.get_secret_value())
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        tenant, api_key = await create_tenant(
            session, name=name, city=city, pix_key=pix_key
        )
    await engine.dispose()
    print(f"tenant:  {tenant.id}")
    print(f"api key: {api_key}")
    print("Store the key now. Only its hash is kept, so it cannot be shown again.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="pix-charge-admin", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-tenant")
    create.add_argument("--name", required=True, help="as payers will see it")
    create.add_argument("--city", required=True)
    create.add_argument("--pix-key", required=True)
    args = parser.parse_args()
    try:
        asyncio.run(_create(args.name, args.city, args.pix_key))
    except ValueError as error:
        raise SystemExit(f"error: {error}") from error


if __name__ == "__main__":
    main()
