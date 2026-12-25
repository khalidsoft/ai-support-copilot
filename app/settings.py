from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import field_validator
import os


class Settings(BaseSettings):
    auth_enabled: bool = True
    openai_api_key: str = ""
    openai_model: str = "gpt-4.1-mini"
    entra_tenant_id: str = ""
    entra_client_id: str = ""
    entra_client_secret: str = ""
    entra_redirect_uri: str = ""
    session_secret: str = ""
    session_cookie_secure: bool = False
    rate_limit_requests: int = 10
    rate_limit_window_seconds: int = 60
    database_path: str = "data/incidents.db"
    database_url: str = ""
    database_host: str = ""
    database_user: str = ""
    database_password: str = ""
    database_name: str = "incidents"
    database_sslmode: str = "require"
    cosmos_endpoint: str = ""
    cosmos_key: str = ""
    cosmos_database: str = "ai-support-copilot"
    cosmos_container: str = "incidents"

    @field_validator("session_secret", mode="before")
    @classmethod
    def validate_session_secret(cls, value: str) -> str:
        # In production (HTTPS), SESSION_SECRET is mandatory
        is_production = os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"
        if is_production and not value:
            raise ValueError(
                "SESSION_SECRET is required in production. "
                "Generate a secure random string (e.g., python -c 'import secrets; print(secrets.token_urlsafe(48))') "
                "and set it in your .env file."
            )
        if value and len(value) < 32:
            raise ValueError("SESSION_SECRET must contain at least 32 characters for security")
        return value

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()
