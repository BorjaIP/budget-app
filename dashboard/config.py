"""Centralised application settings via pydantic-settings.

All environment variables are read on import and validated up-front.
Using `pydantic-settings` gives us:
- type-safe parsing (booleans, ints, urls, paths)
- `.env` file support out of the box
- clear errors when a required variable is missing
- a single source of truth for every env var the app touches.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ------------------------------------------------------------------
    # Database
    # ------------------------------------------------------------------
    # e.g. sqlite:///data/expenses.db   (local dev)
    #      postgresql+psycopg2://user:pass@postgres:5432/budget  (docker)
    database_url: str = "sqlite:///data/expenses.db"

    # ------------------------------------------------------------------
    # Ollama LLM
    # ------------------------------------------------------------------
    ollama_base_url: str = "http://localhost:11434"
    # Model answers below this joint probability are flagged "por revisar". Not calibrated:
    # check the share of flagged rows that were wrong and adjust.
    llm_confidence_threshold: float = 0.6

    # ------------------------------------------------------------------
    # Enable Banking (bank sync). Empty values turn it off; the key file lives outside the repo, mode 0600.
    # ------------------------------------------------------------------
    enable_banking_app_id: str = ""
    enable_banking_key_path: str = ""
    # Where the bank sends the browser back; it must be one of the application's allowed redirect URLs.
    enable_banking_redirect_url: str = "http://localhost:3000/banking/callback"
    # A scheduled sync skips accounts synced more recently than this (two runs a day fit the 4-calls budget).
    banking_sync_hours: int = 12

    # ------------------------------------------------------------------
    # Reflex / runtime
    # ------------------------------------------------------------------
    uploaded_files_dir: str = "data/uploaded_files"
    # INFO logs counts and timings only; DEBUG also logs concepts and model answers.
    log_level: str = "INFO"


settings = Settings()
