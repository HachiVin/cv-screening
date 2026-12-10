"""Membaca konfigurasi dari .env. Nilai rahasia tidak pernah dicetak."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
GROQ_BASE_URL = "https://api.groq.com/openai/v1"


@dataclass(frozen=True)
class Settings:
    """Konfigurasi aplikasi."""

    groq_api_key: str = field(repr=False)
    llm_model: str


def load_settings() -> Settings:
    """Baca .env di root project; gagal dengan pesan jelas bila variabel kosong."""
    load_dotenv(ROOT / ".env")
    missing = [name for name in ("GROQ_API_KEY", "LLM_MODEL") if not os.getenv(name)]
    if missing:
        raise RuntimeError(f"Variabel belum diisi di .env: {', '.join(missing)}")
    return Settings(groq_api_key=os.environ["GROQ_API_KEY"], llm_model=os.environ["LLM_MODEL"])
