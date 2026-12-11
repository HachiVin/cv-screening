"""Koneksi Postgres dan penyimpanan hasil pipeline (sql/schema.sql).

Data pribadi asli hanya ditulis ke skema `pribadi`. Tabel lain hanya menerima
teks tersamar dan hasil turunannya.

`result_rows` menyusun isi setiap tabel dari hasil pipeline sebagai dict biasa;
dipakai oleh PostgresRepository dan oleh repositori memori di test, sehingga
dashboard membaca bentuk data yang sama di keduanya.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from screening.pipeline import PipelineResult, StepLog
from screening.schema import Criteria
from screening.scoring import SCORING_VERSION

PERSONAL_TABLE = "pribadi.data_pribadi"
RESULT_TABLES = (PERSONAL_TABLE, "ekstraksi", "penilaian", "skor")
DECISIONS = ("setuju", "tolak", "ubah_kategori")
QUEUE_TABLE = "pribadi.antrean"
QUEUED, RUNNING, DONE, FAILED = "antre", "sedang diproses", "selesai", "gagal"
IN_PROGRESS = (QUEUED, RUNNING)


@dataclass(frozen=True)
class Job:
    """Satu CV yang diambil worker dari antrean."""

    kandidat_id: int
    lowongan_id: str
    sumber: str
    nama_file: str
    data: bytes = field(repr=False)
    percobaan: int  # termasuk pengambilan ini (mulai 1)


class Repository(Protocol):
    """Operasi penyimpanan yang dipakai API dan dashboard (versi memori di test)."""

    def get_criteria(self, lowongan_id: str) -> Criteria | None: ...
    def find_candidate(self, lowongan_id: str, file_sha256: str) -> tuple[int, str] | None: ...
    def enqueue(self, lowongan_id: str, sumber: str, file_sha256: str, data: bytes,
                nama_file: str) -> int: ...  # fmt: skip
    def resubmit(self, kandidat_id: int, sumber: str, data: bytes, nama_file: str) -> None: ...
    def claim_job(self, worker: str) -> Job | None: ...
    def requeue_job(self, kandidat_id: int, delay_seconds: float, note: str) -> None: ...
    def recover_stale(self, older_than_seconds: float) -> int: ...
    def job_status(self, kandidat_id: int) -> dict | None: ...
    def queued_folder_files(self) -> dict[str, list[str]]: ...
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
    def has_original_file(self, kandidat_id: int) -> bool: ...
    def original_file(self, kandidat_id: int) -> bytes | None: ...


def _plain(value: Any) -> Any:
    """Ubah ke struktur JSON biasa (sama seperti yang dikembalikan kolom json/jsonb)."""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


ORIGINAL_TABLE = "pribadi.berkas_cv"


def _store_original(conn: Any, kandidat_id: int, data: bytes, nama_file: str) -> None:
    """Simpan CV asli (semua jalur) di skema pribadi; ikut terhapus lewat CASCADE."""
    conn.execute(
        f"INSERT INTO {ORIGINAL_TABLE} (kandidat_id, berkas, nama_file) VALUES (%s, %s, %s) "
        "ON CONFLICT (kandidat_id) DO UPDATE SET berkas = EXCLUDED.berkas, "
        "nama_file = EXCLUDED.nama_file, disimpan_pada = now()",
        (kandidat_id, data, nama_file),
    )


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

    # ------------------------------------------------------------ antrean

    def enqueue(
        self, lowongan_id: str, sumber: str, file_sha256: str, data: bytes, nama_file: str
    ) -> int:
        """Kandidat baru berstatus 'antre' beserta berkasnya, dalam satu transaksi.
        Gagal bila hash sudah ada (UNIQUE lowongan + hash)."""
        with self._connect() as conn, conn.transaction():
            row = conn.execute(
                "INSERT INTO kandidat (lowongan_id, sumber, file_sha256, status) "
                "VALUES (%s, %s, %s, 'antre') RETURNING id",
                (lowongan_id, sumber, file_sha256),
            ).fetchone()
            conn.execute(
                f"INSERT INTO {QUEUE_TABLE} (kandidat_id, berkas, nama_file) VALUES (%s, %s, %s)",
                (row["id"], data, nama_file),
            )
            _store_original(conn, row["id"], data, nama_file)
        return int(row["id"])

    def resubmit(self, kandidat_id: int, sumber: str, data: bytes, nama_file: str) -> None:
        """Masukkan ulang kandidat yang sebelumnya gagal ke antrean."""
        with self._connect() as conn, conn.transaction():
            conn.execute(
                "UPDATE kandidat SET status = 'antre', error = NULL, sumber = %s, "
                "diterima_pada = now() WHERE id = %s",
                (sumber, kandidat_id),
            )
            conn.execute(
                f"INSERT INTO {QUEUE_TABLE} (kandidat_id, berkas, nama_file) VALUES (%s, %s, %s) "
                "ON CONFLICT (kandidat_id) DO UPDATE SET berkas = EXCLUDED.berkas, "
                "nama_file = EXCLUDED.nama_file, percobaan = 0, tersedia_pada = now(), "
                "diambil_pada = NULL, worker = NULL",
                (kandidat_id, data, nama_file),
            )
            _store_original(conn, kandidat_id, data, nama_file)

    def claim_job(self, worker: str) -> Job | None:
        """Ambil satu CV yang siap (FOR UPDATE SKIP LOCKED) dan tandai 'sedang diproses'."""
        with self._connect() as conn, conn.transaction():
            row = conn.execute(_CLAIM_SQL, (worker,)).fetchone()
            if row is None:
                return None
            info = conn.execute(
                "UPDATE kandidat SET status = 'sedang diproses' WHERE id = %s "
                "RETURNING lowongan_id, sumber",
                (row["kandidat_id"],),
            ).fetchone()
        return Job(int(row["kandidat_id"]), info["lowongan_id"], info["sumber"],
                   row["nama_file"], bytes(row["berkas"]), int(row["percobaan"]))  # fmt: skip

    def requeue_job(self, kandidat_id: int, delay_seconds: float, note: str) -> None:
        """Kembalikan CV ke antrean; baru boleh diambil lagi setelah `delay_seconds`."""
        with self._connect() as conn, conn.transaction():
            conn.execute(
                f"UPDATE {QUEUE_TABLE} SET diambil_pada = NULL, worker = NULL, "
                "tersedia_pada = now() + make_interval(secs => %s) WHERE kandidat_id = %s",
                (delay_seconds, kandidat_id),
            )
            conn.execute(
                "UPDATE kandidat SET status = 'antre', error = %s WHERE id = %s",
                (note[:1000], kandidat_id),
            )

    def recover_stale(self, older_than_seconds: float) -> int:
        """Saat start: CV 'sedang diproses' yang macet lebih lama dari batas dikembalikan ke
        antrean. Kandidat 'sedang diproses' tanpa berkas di antrean (sisa pemrosesan sinkron
        lama) ditandai gagal supaya bisa dikirim ulang. Kembalikan jumlah yang diantrekan."""
        with self._connect() as conn, conn.transaction():
            rows = conn.execute(
                f"UPDATE {QUEUE_TABLE} SET diambil_pada = NULL, worker = NULL "
                "WHERE diambil_pada < now() - make_interval(secs => %s) RETURNING kandidat_id",
                (older_than_seconds,),
            ).fetchall()
            ids = [r["kandidat_id"] for r in rows]
            conn.execute(
                "UPDATE kandidat SET status = 'antre', "
                "error = 'dikembalikan ke antrean setelah restart' WHERE id = ANY(%s)",
                (ids,),
            )
            conn.execute(
                "UPDATE kandidat k SET status = 'gagal', error = 'terputus saat restart; "
                "kirim ulang berkasnya' WHERE k.status = 'sedang diproses' AND NOT EXISTS "
                f"(SELECT 1 FROM {QUEUE_TABLE} a WHERE a.kandidat_id = k.id)"
            )
        return len(ids)

    def queued_folder_files(self) -> dict[str, list[str]]:
        """{lowongan: [nama berkas]} CV dari folder yang masih di antrean (antre atau sedang
        diproses). n8n melewati berkas ini supaya setiap berkas hanya dikirim sekali."""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT k.lowongan_id, a.nama_file FROM {QUEUE_TABLE} a "
                "JOIN kandidat k ON k.id = a.kandidat_id WHERE k.sumber = 'folder' "
                "ORDER BY k.lowongan_id, a.nama_file"
            ).fetchall()
        out: dict[str, list[str]] = {}
        for row in rows:
            out.setdefault(row["lowongan_id"], []).append(row["nama_file"])
        return out

    def job_status(self, kandidat_id: int) -> dict | None:
        """Status satu kandidat untuk GET /kandidat/{id}/status (tanpa data pribadi)."""
        with self._connect() as conn:
            row = conn.execute(_STATUS_SQL, (kandidat_id,)).fetchone()
        return _number(row) if row else None

    def save_failure(self, kandidat_id: int, error: str, steps: list[StepLog]) -> None:
        """Tandai gagal (permanen), simpan jejak sampai titik gagal, dan keluarkan dari
        antrean, dalam satu transaksi."""
        with self._connect() as conn, conn.transaction():
            conn.execute(
                "UPDATE kandidat SET status = 'gagal', error = %s WHERE id = %s",
                (error[:1000], kandidat_id),
            )
            conn.execute(f"DELETE FROM {QUEUE_TABLE} WHERE kandidat_id = %s", (kandidat_id,))
            _insert_steps(conn, kandidat_id, steps)

    def save_steps(self, kandidat_id: int, steps: list[StepLog]) -> None:
        """Simpan jejak langkah."""
        with self._connect() as conn:
            _insert_steps(conn, kandidat_id, steps)

    # ------------------------------------------------------------ CV asli

    def has_original_file(self, kandidat_id: int) -> bool:
        """True bila CV asli kandidat tersimpan (tanpa memuat isinya)."""
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT 1 FROM {ORIGINAL_TABLE} WHERE kandidat_id = %s", (kandidat_id,)
            ).fetchone()
        return row is not None

    def original_file(self, kandidat_id: int) -> bytes | None:
        """Isi CV asli kandidat (None bila tidak tersimpan)."""
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT berkas FROM {ORIGINAL_TABLE} WHERE kandidat_id = %s", (kandidat_id,)
            ).fetchone()
        return bytes(row["berkas"]) if row else None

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
        """Simpan semua hasil dan keluarkan dari antrean, dalam satu transaksi (sehingga CV
        yang sudah selesai tidak pernah diproses ulang setelah restart)."""
        rows = result_rows(nama_file, result)
        with self._connect() as conn, conn.transaction():
            conn.execute(f"DELETE FROM {QUEUE_TABLE} WHERE kandidat_id = %s", (kandidat_id,))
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
       e.layout, p.nama, p.nama_file, s.total, s.kategori, s.tanda, s.gerbang, s.alasan,
       row_to_json(d) AS keputusan, a.percobaan, a.tersedia_pada, a.worker
FROM kandidat k
LEFT JOIN pribadi.data_pribadi p ON p.kandidat_id = k.id
LEFT JOIN pribadi.antrean a ON a.kandidat_id = k.id
LEFT JOIN ekstraksi e ON e.kandidat_id = k.id
LEFT JOIN skor s ON s.kandidat_id = k.id
LEFT JOIN LATERAL (
    SELECT keputusan, kategori_baru, alasan, oleh, dibuat_pada FROM keputusan_hr h
    WHERE h.kandidat_id = k.id ORDER BY h.dibuat_pada DESC, h.id DESC LIMIT 1
) d ON true
ORDER BY k.id
"""


_CLAIM_SQL = f"""
WITH siap AS (
    SELECT kandidat_id FROM {QUEUE_TABLE}
    WHERE diambil_pada IS NULL AND tersedia_pada <= now()
    ORDER BY tersedia_pada, kandidat_id
    LIMIT 1
    FOR UPDATE SKIP LOCKED
)
UPDATE {QUEUE_TABLE} a SET diambil_pada = now(), worker = %s, percobaan = a.percobaan + 1
FROM siap WHERE a.kandidat_id = siap.kandidat_id
RETURNING a.kandidat_id, a.berkas, a.nama_file, a.percobaan
"""

_STATUS_SQL = f"""
SELECT k.id AS kandidat_id, k.status, k.error, a.percobaan, a.tersedia_pada,
       s.total, s.kategori, s.tanda
FROM kandidat k
LEFT JOIN {QUEUE_TABLE} a ON a.kandidat_id = k.id
LEFT JOIN skor s ON s.kandidat_id = k.id
WHERE k.id = %s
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
