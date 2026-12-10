"""Ekspor ringkasan hasil penilaian untuk evaluasi antarversi, TANPA data pribadi.

Hanya angka dan status: nomor kandidat (dari nama berkas "CV Sample N"), skor per
komponen, total, kategori, status gerbang, bulan per label, dan versi. Tidak ada
nama, kontak, jabatan, perusahaan, maupun kutipan.

    docker compose exec -T app python -m screening.results_export > evaluasi/hasil_vN.json
"""

from __future__ import annotations

import json
import os
import re

SAMPLE_RE = re.compile(r"^CV Sample (\d+)\.(?:pdf|docx)$", re.IGNORECASE)
MONTH_KEYS = ("relevan", "sebagian", "tidak", "total", "efektif")

QUERY = """
SELECT p.nama_file, s.total, s.kategori, s.komponen, s.gerbang, s.bulan,
       s.versi_penilaian, pe.prompt_version AS prompt_penilaian,
       e.prompt_version AS prompt_ekstraksi
FROM kandidat k
JOIN skor s ON s.kandidat_id = k.id
JOIN penilaian pe ON pe.kandidat_id = k.id
JOIN ekstraksi e ON e.kandidat_id = k.id
JOIN pribadi.data_pribadi p ON p.kandidat_id = k.id
ORDER BY k.id
"""


def sample_number(nama_file: str | None) -> int | None:
    """Nomor kandidat dari nama berkas contoh; None untuk berkas lain (tidak diekspor)."""
    match = SAMPLE_RE.match((nama_file or "").strip())
    return int(match.group(1)) if match else None


def summarize(nomor: int, row: dict) -> dict:
    """Ringkasan satu kandidat (hanya angka dan status)."""
    return {
        "kandidat": nomor,
        "versi_penilaian": row["versi_penilaian"],
        "prompt_penilaian": row["prompt_penilaian"],
        "prompt_ekstraksi": row["prompt_ekstraksi"],
        "komponen": {k: round(float(v), 2) for k, v in row["komponen"].items()},
        "total": float(row["total"]),
        "kategori": row["kategori"],
        "gerbang": {k: v["status"] for k, v in row["gerbang"].items()},
        "bulan": {k: row["bulan"][k] for k in MONTH_KEYS if k in row["bulan"]},
    }


def export(rows: list[dict]) -> list[dict]:
    """Ringkasan kandidat contoh, urut nomor. Berkas lain dilewati."""
    out = [summarize(n, r) for r in rows if (n := sample_number(r["nama_file"])) is not None]
    return sorted(out, key=lambda x: x["kandidat"])


def _main() -> None:
    from screening.db import PostgresRepository

    repo = PostgresRepository(os.environ["DATABASE_URL"])
    with repo._connect() as conn:
        rows = conn.execute(QUERY).fetchall()
    print(json.dumps(export(rows), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _main()
