"""Fixture bersama."""

from tests.test_api import setup  # noqa: F401  (/ingest dengan repositori memori dan LLM palsu)
from tests.test_dashboard import app_client  # noqa: F401  (dashboard dengan login, dipakai test_audit)
