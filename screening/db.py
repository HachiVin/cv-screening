"""Koneksi Postgres dan penyimpanan hasil pipeline (sql/schema.sql).

Data pribadi asli hanya ditulis ke skema `pribadi`. Tabel lain hanya menerima
teks tersamar dan hasil turunannya.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Protocol

from screening.pipeline import PipelineResult, StepLog
from screening.schema import Criteria


class Candidate(Protocol):
    """Baris kandidat yang dibutuhkan API."""

    id: int
    status: str


class Repository(Protocol):
    """Operasi penyimpanan yang dipakai API (diganti versi memori di test)."""

    def get_criteria(self, lowongan_id: str) -> Criteria | None: ...
    def find_candidate(self, lowongan_id: str, file_sha256: str) -> tuple[int, str] | None: ...
    def create_candidate(self, lowongan_id: str, sumber: str, file_sha256: str) -> int: ...
    def restart_candidate(self, kandidat_id: int, sumber: str) -> None: ...
    def save_success(self, kandidat_id: int, nama_file: str, result: PipelineResult) -> None: ...
    def save_failure(self, kandidat_id: int, error: str, steps: list[StepLog]) -> None: ...
    def save_steps(self, kandidat_id: int, steps: list[StepLog]) -> None: ...
    def ping(self) -> bool: ...


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


class PostgresRepository:
    """Implementasi Repository dengan psycopg 3. Satu koneksi per permintaan."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self):
        import psycopg

        return psycopg.connect(self._dsn, connect_timeout=5)

    def ping(self) -> bool:
        """Apakah database bisa dihubungi?"""
        try:
            with self._connect() as conn:
                conn.execute("SELECT 1")
            return True
        except Exception:
            return False

    def apply_schema(self, path: Path) -> None:
        """Jalankan sql/schema.sql (idempoten: IF NOT EXISTS)."""
        with self._connect() as conn:
            conn.execute(path.read_text(encoding="utf-8"))

    def load_criteria_dir(self, directory: Path) -> list[str]:
        """Muat (upsert) semua criteria/*.json ke tabel lowongan."""
        loaded: list[str] = []
        with self._connect() as conn:
            for path in sorted(directory.glob("*.json")):
                criteria = Criteria.model_validate_json(path.read_text(encoding="utf-8"))
                conn.execute(
                    """INSERT INTO lowongan (id, nama, kriteria) VALUES (%s, %s, %s)
                       ON CONFLICT (id) DO UPDATE
                       SET nama = EXCLUDED.nama, kriteria = EXCLUDED.kriteria,
                           diperbarui = now()""",
                    (path.stem, criteria.lowongan, criteria.model_dump_json()),
                )
                loaded.append(path.stem)
        return loaded

    def get_criteria(self, lowongan_id: str) -> Criteria | None:
        """Kriteria lowongan dari database."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT kriteria FROM lowongan WHERE id = %s", (lowongan_id,)
            ).fetchone()
        return Criteria.model_validate(row[0]) if row else None

    def find_candidate(self, lowongan_id: str, file_sha256: str) -> tuple[int, str] | None:
        """(id, status) kandidat dengan file yang sama untuk lowongan ini."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, status FROM kandidat WHERE lowongan_id = %s AND file_sha256 = %s",
                (lowongan_id, file_sha256),
            ).fetchone()
        return (row[0], row[1]) if row else None

    def create_candidate(self, lowongan_id: str, sumber: str, file_sha256: str) -> int:
        """Buat kandidat baru berstatus 'diproses'. Gagal bila hash sudah ada (UNIQUE)."""
        with self._connect() as conn:
            row = conn.execute(
                "INSERT INTO kandidat (lowongan_id, sumber, file_sha256) VALUES (%s, %s, %s) "
                "RETURNING id",
                (lowongan_id, sumber, file_sha256),
            ).fetchone()
        return int(row[0])

    def restart_candidate(self, kandidat_id: int, sumber: str) -> None:
        """Proses ulang kandidat yang sebelumnya gagal."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE kandidat SET status = 'diproses', error = NULL, sumber = %s, "
                "diterima_pada = now() WHERE id = %s",
                (sumber, kandidat_id),
            )

    def save_failure(self, kandidat_id: int, error: str, steps: list[StepLog]) -> None:
        """Tandai gagal dan simpan jejak langkah sampai titik gagal."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE kandidat SET status = 'gagal', error = %s WHERE id = %s",
                (error[:1000], kandidat_id),
            )
            _insert_steps(conn, kandidat_id, steps)

    def save_steps(self, kandidat_id: int, steps: list[StepLog]) -> None:
        """Simpan jejak langkah."""
        with self._connect() as conn:
            _insert_steps(conn, kandidat_id, steps)

    def save_success(self, kandidat_id: int, nama_file: str, result: PipelineResult) -> None:
        """Simpan semua hasil dalam satu transaksi."""
        with self._connect() as conn, conn.transaction():
            for table in ("pribadi.data_pribadi", "ekstraksi", "penilaian", "skor"):
                conn.execute(f"DELETE FROM {table} WHERE kandidat_id = %s", (kandidat_id,))
            _insert_personal(conn, kandidat_id, nama_file, result)
            _insert_extraction(conn, kandidat_id, result)
            _insert_assessment(conn, kandidat_id, result)
            _insert_score(conn, kandidat_id, result)
            conn.execute(
                "UPDATE kandidat SET status = 'selesai', error = NULL WHERE id = %s", (kandidat_id,)
            )


def _insert_personal(conn, kandidat_id: int, nama_file: str, result: PipelineResult) -> None:
    found = result.masked.found
    conn.execute(
        """INSERT INTO pribadi.data_pribadi
           (kandidat_id, nama_file, nama, email, telepon, tanggal_lahir, alamat, link)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            kandidat_id, nama_file, _json(found.names), _json(found.emails), _json(found.phones),
            _json(found.birth_dates), _json(found.addresses), _json(found.links),
        ),
    )  # fmt: skip


def _insert_extraction(conn, kandidat_id: int, result: PipelineResult) -> None:
    ex, pdf = result.extraction, result.pdf
    conn.execute(
        """INSERT INTO ekstraksi (kandidat_id, teks_tersamar, halaman, layout, perlu_ocr, model,
           prompt_version, data, kutipan_gagal) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            kandidat_id, result.masked.masked_text, pdf.page_count, pdf.layout, pdf.needs_ocr,
            ex.model, ex.prompt_version, ex.data.model_dump_json(), _json(ex.quote_failures),
        ),
    )  # fmt: skip


def _insert_assessment(conn, kandidat_id: int, result: PipelineResult) -> None:
    a = result.assessment
    sims = [asdict(s) for s in result.similarities] if result.similarities is not None else None
    conn.execute(
        """INSERT INTO penilaian (kandidat_id, model, prompt_version, label, kompetensi,
           jawaban_llm, tanda, kemiripan) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            kandidat_id, a.model, a.prompt_version,
            _json([x.model_dump(mode="json") for x in a.labels]),
            _json([asdict(c) for c in a.competencies]),
            a.answer.model_dump_json() if a.answer else None,
            _json(a.flags), _json(sims) if sims is not None else None,
        ),
    )  # fmt: skip


def _insert_score(conn, kandidat_id: int, result: PipelineResult) -> None:
    s = result.score
    conn.execute(
        """INSERT INTO skor (kandidat_id, total, kategori, komponen, gerbang, bulan, tanda, alasan,
           tanggal_proses) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CURRENT_DATE)""",
        (
            kandidat_id, s.total, s.category, _json(s.components),
            _json({k: asdict(v) for k, v in s.gates.items()}),
            _json({**asdict(s.months), "efektif": s.effective_months}),
            _json(s.flags), _json(s.reasons),
        ),
    )  # fmt: skip


def _insert_steps(conn, kandidat_id: int, steps: list[StepLog]) -> None:
    for step in steps:
        conn.execute(
            """INSERT INTO jejak_langkah (kandidat_id, langkah, status, model, prompt_tokens,
               completion_tokens, detik, jeda_429_detik, catatan)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                kandidat_id, step.langkah, step.status, step.model, step.prompt_tokens,
                step.completion_tokens, step.detik, step.jeda_429_detik, step.catatan,
            ),
        )  # fmt: skip
