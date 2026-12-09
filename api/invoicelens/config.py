from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed, validated environment; the process fails fast on a bad value."""

    model_config = SettingsConfigDict(env_prefix="", extra="ignore")

    database_url: str = "postgresql://postgres:postgres@localhost:5432/invoicelens"
    cors_origins: str = "http://localhost:3002"
    # "offline": UBL parser + rule-based PDF text + replayed sample photos (no key).
    # "openai": any OpenAI-compatible endpoint (Gemini, Groq, Ollama) reads PDFs and photos.
    extractor: Literal["offline", "openai"] = "offline"
    llm_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = "gemini-2.0-flash"
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    auto_approve: bool = True
    review_lease_seconds: int = Field(default=300, ge=10, le=3600)
    demo_seed: bool = False
