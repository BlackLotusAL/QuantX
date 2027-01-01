"""Environment-backed configuration (secrets loaded from local .env only)."""

from __future__ import annotations

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class QuantXSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    quantx_db_path: str = "data/quantx.db"
    quantx_host: str = "127.0.0.1"
    quantx_port: int = 8000
    quantx_eastmoney_pdf_password: str = ""
    quantx_freqtrade_url: str = "http://127.0.0.1:8080"
    quantx_freqtrade_user: str = ""
    quantx_freqtrade_pass: str = ""

    # Module 2 (P2): OpenAI-compatible LLM & optional data keys (never logged)
    quantx_llm_base_url: str = ""
    quantx_llm_api_key: str = ""
    quantx_llm_model: str = ""
    quantx_llm_enable_web_search: bool = True
    tickflow_api_key: str = ""

    @property
    def db_path(self) -> Path:
        p = Path(self.quantx_db_path)
        if not p.is_absolute():
            p = Path.cwd() / p
        p.parent.mkdir(parents=True, exist_ok=True)
        return p


def get_settings() -> QuantXSettings:
    return QuantXSettings()
