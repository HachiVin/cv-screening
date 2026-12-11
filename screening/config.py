"""Membaca konfigurasi dari .env. Nilai rahasia tidak pernah dicetak."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_PIPELINE_TIMEOUT = 240.0  # detik untuk satu CV di worker
DEFAULT_WORKER_COUNT = 1  # kuota Groq gratis kecil; lebih banyak worker tidak mempercepat


@dataclass(frozen=True)
class Settings:
    """Konfigurasi LLM."""

    groq_api_key: str = field(repr=False)
    llm_model: str


@dataclass(frozen=True)
class AppSettings:
    """Konfigurasi API dan database."""

    database_url: str = field(repr=False)
    ingest_api_key: str = field(repr=False)
    pipeline_timeout: float = DEFAULT_PIPELINE_TIMEOUT
    llm_cache_dir: Path | None = None  # mode pengembangan: pakai cache file LLM
    criteria_dir: Path = ROOT / "criteria"
    inbox_dir: Path | None = None  # folder intake n8n (simulasi ekspor JobStreet)
    dashboard_user: str = field(default="", repr=False)  # login dashboard; kosong = 503
    dashboard_password: str = field(default="", repr=False)
    retention_days: int | None = None  # RETENSI_HARI; kosong = retensi nonaktif
    worker_count: int = DEFAULT_WORKER_COUNT  # WORKER_COUNT: thread worker antrean


def _require(*names: str) -> None:
    load_dotenv(ROOT / ".env")
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        raise RuntimeError(f"Variabel belum diisi di .env: {', '.join(missing)}")


def load_settings() -> Settings:
    """Baca konfigurasi LLM; gagal dengan pesan jelas bila variabel kosong."""
    _require("GROQ_API_KEY", "LLM_MODEL")
    return Settings(groq_api_key=os.environ["GROQ_API_KEY"], llm_model=os.environ["LLM_MODEL"])


def load_app_settings() -> AppSettings:
    """Baca konfigurasi API; gagal dengan pesan jelas bila variabel kosong."""
    _require("DATABASE_URL", "INGEST_API_KEY")
    cache = os.getenv("LLM_CACHE_DIR")
    return AppSettings(
        database_url=os.environ["DATABASE_URL"],
        ingest_api_key=os.environ["INGEST_API_KEY"],
        pipeline_timeout=float(os.getenv("PIPELINE_TIMEOUT", DEFAULT_PIPELINE_TIMEOUT)),
        llm_cache_dir=Path(cache) if cache else None,
        criteria_dir=Path(os.getenv("CRITERIA_DIR", ROOT / "criteria")),
        inbox_dir=Path(inbox) if (inbox := os.getenv("INBOX_DIR")) else None,
        dashboard_user=os.getenv("DASHBOARD_USER", ""),
        dashboard_password=os.getenv("DASHBOARD_PASSWORD", ""),
        retention_days=parse_retention_days(os.getenv("RETENSI_HARI", "")),
        worker_count=parse_positive_int("WORKER_COUNT", DEFAULT_WORKER_COUNT),
    )


def parse_positive_int(name: str, default: int) -> int:
    """Bilangan bulat >= 1 dari variabel lingkungan; kosong = bawaan."""
    value = os.getenv(name, "").strip()
    if not value:
        return default
    if not value.isdigit() or int(value) < 1:
        raise RuntimeError(f"{name} harus bilangan bulat >= 1")
    return int(value)


def parse_retention_days(value: str) -> int | None:
    """RETENSI_HARI: kosong = nonaktif (tidak ada angka bawaan). Selain itu bilangan bulat >= 1."""
    value = value.strip()
    if not value:
        return None
    if not value.isdigit() or int(value) < 1:
        raise RuntimeError("RETENSI_HARI harus bilangan bulat >= 1, atau kosong (nonaktif)")
    return int(value)


def load_dingtalk_config():
    """Konfigurasi robot DingTalk. Kosong = notifikasi dilewati ("tidak dikonfigurasi")."""
    from screening.notify import DingTalkConfig

    load_dotenv(ROOT / ".env")
    return DingTalkConfig(
        webhook_url=os.getenv("DINGTALK_WEBHOOK_URL", ""),
        secret=os.getenv("DINGTALK_SECRET", ""),
        dashboard_url=os.getenv("DASHBOARD_URL") or "http://127.0.0.1:8200",
    )
