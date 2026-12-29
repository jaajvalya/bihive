"""Process configuration. Values come from environment variables prefixed BIHIVE_."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BIHIVE_", env_file=ROOT / ".env", extra="ignore")

    environment: Literal["local", "test", "production"] = "local"
    public_url: str = "http://localhost:8000"
    data_dir: Path = ROOT / ".data"
    database_url: str = ""
    redis_url: str = ""

    # Sign-in. "demo" shows a persona picker and is refused in production.
    demo_sign_in: bool = True
    sample_data: bool = True
    entra_tenant_id: str = ""
    entra_client_id: str = ""
    entra_client_secret_name: str = "entra-client-secret"  # noqa: S105  (a name, not a secret)

    # Azure services. Empty values select the local stand-in.
    key_vault_url: str = ""
    blob_account_url: str = ""
    blob_container: str = "exports"
    audit_container: str = "audit"
    service_bus_namespace: str = ""
    service_bus_queue: str = "bihive-jobs"
    foundry_endpoint: str = ""
    foundry_api_version: str = "2026-10-01"

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password_name: str = "smtp-password"  # noqa: S105

    embedded_worker: bool = True
    chromium_channel: str = "chrome"
    trusted_proxy_hops: int = 0

    query_timeout_seconds: int = 60
    cache_ttl_seconds: int = 900
    rate_limit_per_minute: int = 120
    ai_rate_limit_per_minute: int = 10
    sign_in_limit_per_minute: int = 20

    @model_validator(mode="after")
    def _finish(self) -> "Settings":
        if not self.database_url:
            self.database_url = f"sqlite:///{self.data_dir / 'bihive.db'}"
        if self.environment == "production":
            problems = []
            if self.demo_sign_in:
                problems.append("BIHIVE_DEMO_SIGN_IN must be false")
            if self.sample_data:
                problems.append("BIHIVE_SAMPLE_DATA must be false")
            if not self.key_vault_url:
                problems.append("BIHIVE_KEY_VAULT_URL is required")
            if not self.public_url.startswith("https://"):
                problems.append("BIHIVE_PUBLIC_URL must use https")
            if self.database_url.startswith("sqlite"):
                problems.append("BIHIVE_DATABASE_URL must point to PostgreSQL")
            if problems:
                raise ValueError("Unsafe production configuration: " + "; ".join(problems))
        return self

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings
