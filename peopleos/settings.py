"""Application settings.

Every value comes from environment variables or the `.env` file at the repository root.
Nothing secret is ever hard-coded here. Beginners: `get_settings()` returns one cached
`Settings` object; call `get_settings.cache_clear()` in tests if you change the environment.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- application ----
    peopleos_mode: Literal["demo", "production"] = "demo"
    hardware_profile: str = "ram_4gb"
    company: str = "tbo"
    secret_key: str = "dev-secret-change-me"
    peopleos_master_key: str = ""  # 64 hex chars; empty -> .keys/master.key is created
    demo_password: str = "demo-change-me"
    demo_time_scale: float = 1.0
    log_level: str = "INFO"

    # ---- ports (host side; always bound to 127.0.0.1) ----
    api_port: int = 8000
    web_port: int = 5173
    mocks_port: int = 8100
    postgres_port: int = 5432

    # ---- database ----
    postgres_host: str = "127.0.0.1"
    postgres_user: str = "postgres"
    postgres_password: str = "postgres"
    postgres_db: str = "peopleos"
    postgres_app_password: str = "peopleos_app"
    database_url: str | None = None
    database_admin_url: str | None = None

    # ---- integrations ----
    mocks_base_url: str = "http://127.0.0.1:8100"
    ollama_base_url: str = "http://127.0.0.1:11434"
    groq_api_key: str = ""
    gemini_api_key: str = ""
    gemini_api_key_2: str = ""
    custom_llm_base_url: str = ""
    custom_llm_api_key: str = ""
    models_rules_only: bool = False  # MODELS_RULES_ONLY=true: no model is ever called

    # ---- channels ----
    slack_bot_token: str = ""
    slack_app_token: str = ""
    slack_signing_secret: str = ""
    teams_app_id: str = ""
    teams_app_password: str = ""
    web_base_url: str = ""  # absolute URL of the web app for links in chat messages
    channel_link_by_email: bool = (
        True  # link a Slack/Teams user to the account with the same verified e-mail
    )

    github_url: str = ""

    # ---- chat ----
    chat_idle_minutes: int = 30  # a quiet chat conversation closes after this many minutes

    # ---- derived helpers ----
    @property
    def db_url(self) -> str:
        """Connection string for the non-superuser application role (RLS applies)."""
        if self.database_url:
            return self.database_url
        return (
            f"postgresql://peopleos_app:{quote(self.postgres_app_password, safe='')}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def db_admin_url(self) -> str:
        """Connection string for migrations and seeding (bypasses RLS)."""
        if self.database_admin_url:
            return self.database_admin_url
        return (
            f"postgresql://{quote(self.postgres_user, safe='')}:{quote(self.postgres_password, safe='')}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def company_dir(self) -> Path:
        return REPO_ROOT / "companies" / self.company

    @property
    def web_url(self) -> str:
        """Where chat cards link to (the local dev server unless WEB_BASE_URL says otherwise)."""
        return (self.web_base_url or f"http://127.0.0.1:{self.web_port}").rstrip("/")

    @property
    def is_production(self) -> bool:
        return self.peopleos_mode == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
