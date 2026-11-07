"""Application settings loaded from environment variables / `.env`."""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Resume Editor"
    debug: bool = False
    database_url: str = "sqlite:///./data/app.db"
    secret_key: SecretStr = SecretStr("change-me")
    # AI. Direct Anthropic: set ANTHROPIC_API_KEY. Through a gateway such as OpenRouter:
    # set ANTHROPIC_BASE_URL + ANTHROPIC_AUTH_TOKEN (sent as a Bearer token), use the
    # gateway's model ID, and turn off AI_SERVER_FALLBACK (an Anthropic-API feature).
    anthropic_api_key: SecretStr | None = None
    anthropic_auth_token: SecretStr | None = None
    anthropic_base_url: str | None = None
    anthropic_model: str = "claude-sonnet-5-5"
    ai_server_fallback: bool = True

    # Resume import (RE-18)
    import_max_bytes: int = 5 * 1024 * 1024
    ai_imports_per_hour: int = 10
    ai_import_max_tokens: int = 16000  # output cap per import; lower if a gateway key limits spend

    # Chat (RE-20)
    ai_chat_max_tokens: int = 8000
    ai_chat_messages_per_hour: int = 60

    # Public base URL, used to build links in verification / reset emails.
    base_url: str = "http://localhost:8000"

    # Auth sessions (RE-13)
    session_lifetime_seconds: int = 60 * 60 * 24 * 7  # 7 days
    cookie_secure: bool = True  # set false for local http dev
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None

    @property
    def google_oauth_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)


@lru_cache
def get_settings() -> Settings:
    return Settings()
