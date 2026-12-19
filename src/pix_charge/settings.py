from __future__ import annotations

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Read from PIX_CHARGE_* variables. Without a database URL it does not start."""

    model_config = SettingsConfigDict(env_prefix="PIX_CHARGE_", env_file=".env")

    # SecretStr keeps the password out of tracebacks and of repr(settings).
    database_url: SecretStr
    # Off unless asked for: it allows marking a charge as paid with no payment.
    sandbox: bool = False
