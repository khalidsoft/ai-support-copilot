from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    openai_api_key: str = ""
    openai_model: str = "gpt-4.1-mini"
    api_auth_token: str = ""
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

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
