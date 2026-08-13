"""Application settings, loaded once from environment / .env."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str
    log_level: str = "INFO"

    # Connection pool + database-side timeouts (see app.database) — sized
    # for chat + REST traffic sharing one pool; previously left at
    # SQLAlchemy's bare defaults (pool_size=5, max_overflow=10) with no
    # pool_timeout or statement/lock timeout at all.
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout_seconds: int = 30
    db_statement_timeout_ms: int = 30_000
    db_lock_timeout_ms: int = 10_000

    # How long a NEW/PENDING_REVIEW application may sit untouched before the
    # scheduled expiry sweep moves it to EXPIRED.
    application_expiry_days: int = 30

    # How long a generated offer stays ACTIVE before it auto-expires.
    offer_validity_days: int = 15

    # How often the background scheduler (app.scheduler) runs the expiry
    # sweep and the stale-chat-session cleanup, in hours.
    expiry_sweep_interval_hours: int = 1
    chat_session_cleanup_interval_hours: int = 24

    # Local Ollama server powering the chat intake assistant. The model
    # must support tool calling (Qwen2.5 does; the coder/embedding
    # variants in this project do not).
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    # Ollama defaults num_ctx to 4096 when a request doesn't specify it,
    # regardless of what the model itself supports (qwen2.5:7b goes up to
    # 32768) — too small once the system prompt + tool schemas + a few
    # turns of conversation are in play, so the model silently loses
    # earlier turns and re-asks questions it already has answers to.
    ollama_num_ctx: int = 8192


@lru_cache
def get_settings() -> Settings:
    return Settings()
