"""Variabel antrean dan pengatur laju di .env (screening/config.py)."""

from __future__ import annotations

import pytest

from screening.config import DEFAULT_GROQ_RPM, DEFAULT_GROQ_TPM, parse_flag, parse_positive_int


def test_queue_and_rate_limit_defaults(monkeypatch) -> None:
    for name in ("WORKER_COUNT", "GROQ_TPM", "GROQ_RPM"):
        monkeypatch.delenv(name, raising=False)
    assert parse_positive_int("WORKER_COUNT", 1) == 1
    assert (DEFAULT_GROQ_TPM, DEFAULT_GROQ_RPM) == (8000, 30)
    monkeypatch.setenv("GROQ_TPM", " 6000 ")
    assert parse_positive_int("GROQ_TPM", DEFAULT_GROQ_TPM) == 6000


@pytest.mark.parametrize("value", ["0", "-1", "dua", "1.5"])
def test_invalid_positive_int_is_rejected(monkeypatch, value: str) -> None:
    monkeypatch.setenv("WORKER_COUNT", value)
    with pytest.raises(RuntimeError, match="WORKER_COUNT"):
        parse_positive_int("WORKER_COUNT", 1)


@pytest.mark.parametrize(("value", "expected"), [("", False), ("0", False), ("1", True)])
def test_demo_flag(monkeypatch, value: str, expected: bool) -> None:
    monkeypatch.setenv("DEMO_ANONIM", value)
    assert parse_flag("DEMO_ANONIM") is expected


def test_invalid_demo_flag_is_rejected(monkeypatch) -> None:
    monkeypatch.setenv("DEMO_ANONIM", "ya")
    with pytest.raises(RuntimeError, match="0 atau 1"):
        parse_flag("DEMO_ANONIM")
