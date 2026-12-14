from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    app_name: str = "Humanized Review Writing Expert API"
    app_env: str = "development"
    database_url: str = "sqlite:///./review_expert.db"
    frontend_origin: str = "*"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    openai_realtime_model: str = "gpt-realtime-2.1"
    voice_name: str = "alloy"
    auth_secret: str = "CHANGE_THIS_AUTH_SECRET_BEFORE_DEPLOYMENT"
    crossref_mailto: str = ""
    openalex_api_key: str = ""
    elsevier_api_key: str = ""
    elsevier_insttoken: str = ""
    springer_nature_api_key: str = ""
    wiley_tdm_token: str = ""
    admin_api_key: str = ""
    upload_max_mb: int = 25
    rate_limit_per_minute: int = 120
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    object_storage_bucket: str = ""
    object_storage_endpoint: str = ""
    object_storage_access_key: str = ""
    object_storage_secret_key: str = ""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

settings = Settings()
