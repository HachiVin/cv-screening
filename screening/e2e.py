"""Uji end-to-end: kirim CV ke /ingest milik app yang sedang berjalan, lalu tunggu
sampai worker selesai (GET /kandidat/{id}/status).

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


def send(client, pdf: Path, key: str, lowongan_id: str, sumber: str) -> tuple[int, dict]:
    """Kirim satu CV ke antrean. Kembalikan (status HTTP, isi JSON)."""
    response = client.post(
        "/ingest",
        headers={"X-API-Key": key},
        data={"lowongan_id": lowongan_id, "sumber": sumber},
        files={"file": (pdf.name, pdf.read_bytes(), "application/pdf")},
    )
    return response.status_code, response.json()


def wait_done(client, kandidat_id: int, key: str, timeout: float) -> dict:
    """Tunggu sampai kandidat selesai atau gagal (GET /kandidat/{id}/status)."""
    end = time.monotonic() + timeout
    while True:
        body = client.get(f"/kandidat/{kandidat_id}/status", headers={"X-API-Key": key}).json()
        if body["status"] in ("selesai", "gagal") or time.monotonic() > end:
            return body
        time.sleep(0.5)


def summarize(body: dict) -> str:
    """Satu baris ringkas status akhir."""
    if body.get("status") == "selesai":
        flags = len(body["tanda"])
        return f"kandidat {body['kandidat_id']}: {body['kategori']} {body['skor']}, {flags} tanda"
    if "status" in body:
        reason = body.get("alasan") or body.get("catatan") or ""
        return f"kandidat {body['kandidat_id']}: {body['status']} {reason}".rstrip()
    return json.dumps(body.get("detail", body), ensure_ascii=False)


def _main() -> None:
    import httpx

    parser = argparse.ArgumentParser(description="Uji end-to-end /ingest (antrean).")
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--lowongan", default="junior_architect")
    parser.add_argument("--timeout", type=float, default=600.0)
    args = parser.parse_args()
    key = load_api_key()
    failed = False
    with httpx.Client(base_url=args.url, timeout=60) as client:
        print("health:", client.get("/health").json())
        started = time.perf_counter()
        sent = []  # semua CV dikirim dulu, supaya beberapa worker bisa bekerja bersamaan
        for i, pdf in enumerate(args.pdfs):
            status, body = send(client, pdf, key, args.lowongan, "folder" if i % 2 else "form")
            sent.append((pdf, status, body))
        for pdf, status, body in sent:
            if status == 202:
                body = wait_done(client, body["kandidat_id"], key, args.timeout)
            seconds = time.perf_counter() - started
            print(f"{pdf.stem}: HTTP {status}, {seconds:.1f} s sejak kirim; {summarize(body)}")
            failed |= status not in (202, 409) or body.get("status") == "gagal"
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    _main()
