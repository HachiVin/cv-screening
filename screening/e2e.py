"""Uji end-to-end: kirim CV ke /ingest milik app yang sedang berjalan.

python -m screening.e2e data/samples/CV*.pdf [--url http://127.0.0.1:8200]

API key dibaca dari .env (INGEST_API_KEY) dan tidak pernah dicetak. Sumber
bergantian form/folder supaya kedua nilai teruji. Butuh httpx (requirements-dev).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

DEFAULT_URL = "http://127.0.0.1:8200"


def load_api_key() -> str:
    """INGEST_API_KEY dari .env; gagal dengan pesan jelas bila kosong."""
    from dotenv import dotenv_values

    from screening.config import ROOT

    key = dotenv_values(ROOT / ".env").get("INGEST_API_KEY")
    if not key:
        raise SystemExit("INGEST_API_KEY belum diisi di .env")
    return key


def send(client, pdf: Path, key: str, lowongan_id: str, sumber: str) -> tuple[int, dict, float]:
    """Kirim satu CV. Kembalikan (status HTTP, isi JSON, detik)."""
    started = time.perf_counter()
    response = client.post(
        "/ingest",
        headers={"X-API-Key": key},
        data={"lowongan_id": lowongan_id, "sumber": sumber},
        files={"file": (pdf.name, pdf.read_bytes(), "application/pdf")},
    )
    return response.status_code, response.json(), time.perf_counter() - started


def summarize(status: int, body: dict) -> str:
    """Satu baris ringkas hasil /ingest."""
    if status != 200:
        return json.dumps(body.get("detail", body), ensure_ascii=False)
    flags = len(body["tanda"])
    return f"kandidat {body['kandidat_id']}: {body['kategori']} {body['skor']}, {flags} tanda"


def _main() -> None:
    import httpx

    parser = argparse.ArgumentParser(description="Uji end-to-end /ingest.")
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--lowongan", default="junior_architect")
    parser.add_argument("--timeout", type=float, default=300.0)
    args = parser.parse_args()
    key = load_api_key()
    failed = False
    with httpx.Client(base_url=args.url, timeout=args.timeout) as client:
        print("health:", client.get("/health").json())
        for i, pdf in enumerate(args.pdfs):
            sumber = "folder" if i % 2 else "form"
            status, body, seconds = send(client, pdf, key, args.lowongan, sumber)
            print(f"{pdf.stem}: HTTP {status} ({seconds:.1f} s) {summarize(status, body)}")
            failed |= status not in (200, 409)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    _main()
