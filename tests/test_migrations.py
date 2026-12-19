from __future__ import annotations

import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from pix_charge.models import Base
from pix_charge.settings import Settings


def test_migrations_and_models_agree(settings: Settings) -> None:
    url = settings.database_url.get_secret_value()
    if not url.startswith("sqlite"):
        return
    engine = sa.create_engine(url.replace("+aiosqlite", ""))
    with engine.connect() as connection:
        context = MigrationContext.configure(connection)
        assert compare_metadata(context, Base.metadata) == []
    engine.dispose()
