from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str
    app_origin: str = "http://localhost:5173"
    webhook_encryption_key_file: Path
    webhook_key_version: int = Field(1, ge=1)
    enabled_markets: str = ""
    display_timezone: str = "Australia/Brisbane"
    max_active_alerts_per_user: int = Field(100, ge=1)
    max_streams: int = Field(100, ge=1)
    max_notification_attempts: int = Field(8, ge=1)
    delivery_concurrency: int = Field(6, ge=1, le=20)
    history_days: int = Field(90, ge=1)
    log_level: str = "INFO"

    @model_validator(mode="after")
    def validate_deployment(self):
        from urllib.parse import urlsplit

        url = urlsplit(self.app_origin)
        if (not url.hostname or url.username or url.password or url.path or url.query or url.fragment
                or url.scheme not in {"http", "https"}
                or (url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"})):
            raise ValueError("APP_ORIGIN must be an HTTPS origin or a loopback development origin")
        ZoneInfo(self.display_timezone)
        return self

    @property
    def secure_cookies(self):
        return self.app_origin.startswith("https://")


@lru_cache
def settings() -> Settings:
    return Settings()
