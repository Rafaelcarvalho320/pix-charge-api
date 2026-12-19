from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from pix_charge.settings import Settings

ROOT = Path(__file__).parent.parent


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """A migrated, empty database: PostgreSQL in CI, a SQLite file elsewhere."""
    url = os.environ.get("TEST_DATABASE_URL") or (
        f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}"
    )
    config = Config(ROOT / "alembic.ini")
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.attributes["url"] = url
    if "TEST_DATABASE_URL" in os.environ:
        command.downgrade(config, "base")
    command.upgrade(config, "head")
    return Settings(database_url=url, sandbox=True)
