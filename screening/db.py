"""Koneksi Postgres dan penyimpanan hasil pipeline (sql/schema.sql).

Data pribadi asli hanya ditulis ke skema `pribadi`. Tabel lain hanya menerima
teks tersamar dan hasil turunannya.

`result_rows` menyusun isi setiap tabel dari hasil pipeline sebagai dict biasa;
dipakai oleh PostgresRepository dan oleh repositori memori di test, sehingga
dashboard membaca bentuk data yang sama di keduanya.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Protocol

from screening.pipeline import PipelineResult, StepLog
from screening.schema import Criteria
from screening.scoring import SCORING_VERSION

PERSONAL_TABLE = "pribadi.data_pribadi"
RESULT_TABLES = (PERSONAL_TABLE, "ekstraksi", "penilaian", "skor")
DECISIONS = ("setuju", "tolak", "ubah_kategori")


class Repository(Protocol):
    """Operasi penyimpanan yang dipakai API dan dashboard (versi memori di test)."""

    def get_criteria(self, lowongan_id: str) -> Criteria | None: ...
    def find_candidate(self, lowongan_id: str, file_sha256: str) -> tuple[int, str] | None: ...
    def create_candidate(self, lowongan_id: str, sumber: str, file_sha256: str) -> int: ...
    def restart_candidate(self, kandidat_id: int, sumber: str) -> None: ...
    def save_success(self, kandidat_id: int, nama_file: str, result: PipelineResult) -> None: ...
    def save_failure(self, kandidat_id: int, error: str, steps: list[StepLog]) -> None: ...
    def save_steps(self, kandidat_id: int, steps: list[StepLog]) -> None: ...
    def failure_notified(self, kandidat_id: int) -> bool: ...
    def ping(self) -> bool: ...
    def list_candidates(self) -> list[dict]: ...
    def get_candidate(self, kandidat_id: int) -> dict | None: ...
    def add_decision(self, kandidat_id: int, decision: dict) -> None: ...
    def list_vacancies(self) -> list[dict]: ...
    def deletion_target(self, kandidat_id: int) -> dict | None: ...
    def delete_candidate(self, kandidat_id: int, oleh: str, alasan: str, jenis: str) -> bool: ...
    def expired_candidates(self, days: int) -> list[int]: ...
    def candidates_without_language(self) -> list[tuple[int, str]]: ...
    def set_language(self, kandidat_id: int, bahasa: str) -> None: ...


def _plain(value: Any) -> Any:
    """Ubah ke struktur JSON biasa (sama seperti yang dikembalikan kolom json/jsonb)."""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def result_rows(nama_file: str, result: PipelineResult) -> dict[str, dict]:
    """Isi tabel pribadi, ekstraksi, penilaian, dan skor untuk satu kandidat."""
    found, ex, pdf, a, s = (
        result.masked.found, result.extraction, result.pdf, result.assessment, result.score,
    )  # fmt: skip
    sims = [asdict(x) for x in result.similarities] if result.similarities is not None else None
    return {
        PERSONAL_TABLE: {
            "nama_file": nama_file, "nama": found.names, "email": found.emails,
            "telepon": found.phones, "tanggal_lahir": found.birth_dates,
            "alamat": found.addresses, "link": found.links,
        },
        "ekstraksi": {
            "teks_tersamar": result.masked.masked_text, "halaman": pdf.page_count,
            "layout": pdf.layout, "perlu_ocr": pdf.needs_ocr, "model": ex.model,
            "prompt_version": ex.prompt_version, "data": _plain(ex.data.model_dump(mode="json")),
            "kutipan_gagal": ex.quote_failures,
        },
        "penilaian": {
            "model": a.model, "prompt_version": a.prompt_version,
            "label": [x.model_dump(mode="json") for x in a.labels],
            "kompetensi": [asdict(c) for c in a.competencies],
            "jawaban_llm": a.answer.model_dump(mode="json") if a.answer else None,
            "tanda": a.flags, "kemiripan": sims,
        },
        "skor": {
            "total": s.total, "kategori": s.category, "komponen": s.components,
            "gerbang": {k: asdict(v) for k, v in s.gates.items()},
            "bulan": {**asdict(s.months), "efektif": s.effective_months},
            "tanda": s.flags, "alasan": s.reasons,
            "tanggal_proses": result.processed_on.isoformat(),
            "versi_penilaian": SCORING_VERSION, "bukti_tools": s.tool_evidence,
        },
    }  # fmt: skip


class PostgresRepository:
    """Implementasi Repository dengan psycopg 3. Satu koneksi per permintaan."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self):
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(self._dsn, connect_timeout=5, row_factory=dict_row)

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
        return Criteria.model_validate(row["kriteria"]) if row else None

    def find_candidate(self, lowongan_id: str, file_sha256: str) -> tuple[int, str] | None:
        """(id, status) kandidat dengan file yang sama untuk lowongan ini."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, status FROM kandidat WHERE lowongan_id = %s AND file_sha256 = %s",
                (lowongan_id, file_sha256),
            ).fetchone()
        return (row["id"], row["status"]) if row else None

    def create_candidate(self, lowongan_id: str, sumber: str, file_sha256: str) -> int:
        """Buat kandidat baru berstatus 'diproses'. Gagal bila hash sudah ada (UNIQUE)."""
        with self._connect() as conn:
            row = conn.execute(
                "INSERT INTO kandidat (lowongan_id, sumber, file_sha256) VALUES (%s, %s, %s) "
                "RETURNING id",
                (lowongan_id, sumber, file_sha256),
            ).fetchone()
        return int(row["id"])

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

    # ------------------------------------------------------------ hapus data

    def deletion_target(self, kandidat_id: int) -> dict | None:
        """Data yang dibutuhkan untuk mencari berkas kandidat (CV di inbox, cache LLM)."""
        with self._connect() as conn:
            return conn.execute(
                """SELECT k.id, k.lowongan_id, k.status, k.file_sha256,
                          e.teks_tersamar, p.nama_file
                   FROM kandidat k
                   LEFT JOIN ekstraksi e ON e.kandidat_id = k.id
                   LEFT JOIN pribadi.data_pribadi p ON p.kandidat_id = k.id
                   WHERE k.id = %s""",
                (kandidat_id,),
            ).fetchone()

    def delete_candidate(self, kandidat_id: int, oleh: str, alasan: str, jenis: str) -> bool:
        """Hapus kandidat dari semua tabel (CASCADE) dan catat audit, dalam satu transaksi."""
        with self._connect() as conn:
            row = conn.execute(
                "DELETE FROM kandidat WHERE id = %s RETURNING lowongan_id", (kandidat_id,)
            ).fetchone()
            if row is None:
                return False
            conn.execute(
                "INSERT INTO audit_hapus (kandidat_id, lowongan_id, oleh, alasan, jenis) "
                "VALUES (%s, %s, %s, %s, %s)",
                (kandidat_id, row["lowongan_id"], oleh, alasan, jenis),
            )
        return True

    def expired_candidates(self, days: int) -> list[int]:
        """ID kandidat yang diterima lebih dari `days` hari yang lalu."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id FROM kandidat WHERE diterima_pada < now() - make_interval(days => %s) "
                "ORDER BY id",
                (days,),
            ).fetchall()
        return [int(r["id"]) for r in rows]

    def failure_notified(self, kandidat_id: int) -> bool:
        """True bila notifikasi "gagal diproses" sudah pernah terkirim untuk kandidat ini."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM jejak_langkah WHERE kandidat_id = %s "
                "AND langkah = 'notifikasi_gagal' AND status = 'ok' LIMIT 1",
                (kandidat_id,),
            ).fetchone()
        return row is not None

    def save_success(self, kandidat_id: int, nama_file: str, result: PipelineResult) -> None:
        """Simpan semua hasil dalam satu transaksi."""
        rows = result_rows(nama_file, result)
        with self._connect() as conn, conn.transaction():
            for table in RESULT_TABLES:
                conn.execute(f"DELETE FROM {table} WHERE kandidat_id = %s", (kandidat_id,))
                _insert_row(conn, table, kandidat_id, rows[table])
            conn.execute(
                "UPDATE kandidat SET status = 'selesai', error = NULL, bahasa_cv = %s "
                "WHERE id = %s",
                (result.language, kandidat_id),
            )

    def candidates_without_language(self) -> list[tuple[int, str]]:
        """(id, teks tersamar) kandidat selesai yang bahasa CV-nya belum terisi."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT k.id, e.teks_tersamar FROM kandidat k "
                "JOIN ekstraksi e ON e.kandidat_id = k.id WHERE k.bahasa_cv IS NULL ORDER BY k.id"
            ).fetchall()
        return [(int(r["id"]), r["teks_tersamar"]) for r in rows]

    def set_language(self, kandidat_id: int, bahasa: str) -> None:
        """Isi bahasa CV satu kandidat (pengisian ulang kandidat lama)."""
        with self._connect() as conn:
            conn.execute("UPDATE kandidat SET bahasa_cv = %s WHERE id = %s", (bahasa, kandidat_id))

    # ------------------------------------------------------------ dashboard

    def list_candidates(self) -> list[dict]:
        """Semua kandidat dengan nama, skor, dan keputusan HR terakhir."""
        with self._connect() as conn:
            rows = conn.execute(_LIST_SQL).fetchall()
        return [_number(r) for r in rows]

    def get_candidate(self, kandidat_id: int) -> dict | None:
        """Semua data satu kandidat untuk halaman detail."""
        with self._connect() as conn:
            base = conn.execute(
                "SELECT k.*, l.kriteria FROM kandidat k JOIN lowongan l ON l.id = k.lowongan_id "
                "WHERE k.id = %s",
                (kandidat_id,),
            ).fetchone()
            if base is None:
                return None
            detail = {"kandidat": {k: v for k, v in base.items() if k != "kriteria"}}
            detail["kriteria"] = Criteria.model_validate(base["kriteria"])
            for table in RESULT_TABLES:
                row = conn.execute(
                    f"SELECT * FROM {table} WHERE kandidat_id = %s", (kandidat_id,)
                ).fetchone()
                detail[_key(table)] = _number(row) if row else None
            detail["keputusan"] = conn.execute(
                "SELECT * FROM keputusan_hr WHERE kandidat_id = %s ORDER BY dibuat_pada, id",
                (kandidat_id,),
            ).fetchall()
        return detail

    def add_decision(self, kandidat_id: int, decision: dict) -> None:
        """Simpan satu keputusan HR (waktu diisi database)."""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO keputusan_hr (kandidat_id, keputusan, kategori_baru, alasan, oleh) "
                "VALUES (%s, %s, %s, %s, %s)",
                (kandidat_id, decision["keputusan"], decision.get("kategori_baru"),
                 decision["alasan"], decision["oleh"]),
            )  # fmt: skip

    def list_vacancies(self) -> list[dict]:
        """Semua lowongan beserta kriterianya."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM lowongan ORDER BY id").fetchall()
        return [{**r, "kriteria": Criteria.model_validate(r["kriteria"])} for r in rows]


_LIST_SQL = """
SELECT k.id, k.lowongan_id, k.sumber, k.diterima_pada, k.status, k.error, k.bahasa_cv,
       e.layout, p.nama, s.total, s.kategori, s.tanda, s.gerbang, s.alasan,
       row_to_json(d) AS keputusan
FROM kandidat k
LEFT JOIN pribadi.data_pribadi p ON p.kandidat_id = k.id
LEFT JOIN ekstraksi e ON e.kandidat_id = k.id
LEFT JOIN skor s ON s.kandidat_id = k.id
LEFT JOIN LATERAL (
    SELECT keputusan, kategori_baru, alasan, oleh, dibuat_pada FROM keputusan_hr h
    WHERE h.kandidat_id = k.id ORDER BY h.dibuat_pada DESC, h.id DESC LIMIT 1
) d ON true
ORDER BY k.id
"""


def _key(table: str) -> str:
    return "pribadi" if table == PERSONAL_TABLE else table


def _number(row: dict) -> dict:
    """numeric Postgres (Decimal) -> float, supaya sama dengan versi memori."""
    from decimal import Decimal

    return {k: float(v) if isinstance(v, Decimal) else v for k, v in row.items()}


def _insert_row(conn, table: str, kandidat_id: int, row: dict) -> None:
    from psycopg.types.json import Jsonb

    values = [Jsonb(v) if isinstance(v, list | dict) else v for v in row.values()]
    columns = ", ".join(["kandidat_id", *row])
    marks = ", ".join(["%s"] * (len(row) + 1))
    conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", [kandidat_id, *values])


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
