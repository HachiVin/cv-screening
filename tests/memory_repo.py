"""Repositori memori untuk test API dan dashboard.

Menyimpan baris lewat `screening.db.result_rows` (fungsi yang sama dengan Postgres),
lalu dibulatkan lewat JSON supaya bentuknya sama dengan hasil kolom json/jsonb.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta

from screening.db import PERSONAL_TABLE, Job, result_rows
from screening.pipeline import PipelineResult, StepLog
from screening.schema import Criteria, load_criteria

CRITERIA = load_criteria("criteria/junior_architect.json")


class MemoryRepo:
    """Meniru PostgresRepository, termasuk aturan UNIQUE (lowongan, hash)."""

    def __init__(self) -> None:
        self.candidates: dict[int, dict] = {}
        self.rows: dict[int, dict[str, dict]] = {}
        self.personal: dict[int, dict] = {}
        self.results: dict[int, PipelineResult] = {}
        self.steps: dict[int, list[StepLog]] = {}
        self.decisions: list[dict] = []
        self.deletions: list[dict] = []  # audit_hapus
        self.queue: dict[int, dict] = {}  # pribadi.antrean
        self.originals: dict[int, bytes] = {}  # pribadi.berkas_cv
        self._lock = threading.Lock()  # meniru FOR UPDATE SKIP LOCKED antar-thread
        self._clock = datetime(2026, 12, 10, 1, 0, tzinfo=UTC)

    def _now(self) -> datetime:
        self._clock += timedelta(minutes=1)
        return self._clock

    def ping(self) -> bool:
        return True

    def get_criteria(self, lowongan_id: str) -> Criteria | None:
        return CRITERIA if lowongan_id == "junior_architect" else None

    def find_candidate(self, lowongan_id: str, file_sha256: str) -> tuple[int, str] | None:
        for cid, c in self.candidates.items():
            if (c["lowongan_id"], c["file_sha256"]) == (lowongan_id, file_sha256):
                return cid, c["status"]
        return None

    def enqueue(self, lowongan_id: str, sumber: str, file_sha256: str, data: bytes,
                nama_file: str) -> int:  # fmt: skip
        with self._lock:
            if self.find_candidate(lowongan_id, file_sha256) is not None:
                raise ValueError("duplicate key value violates unique constraint")
            cid = max([*self.candidates, *(d["kandidat_id"] for d in self.deletions), 0]) + 1
            self.candidates[cid] = {
                "id": cid, "lowongan_id": lowongan_id, "sumber": sumber,
                "file_sha256": file_sha256, "diterima_pada": self._now(), "status": "antre",
                "error": None, "bahasa_cv": None,
            }  # fmt: skip
            self._put(cid, data, nama_file)
        return cid

    def _put(self, cid: int, data: bytes, nama_file: str) -> None:
        self.originals[cid] = data
        self.queue[cid] = {
            "berkas": data,
            "nama_file": nama_file,
            "percobaan": 0,
            "tersedia_pada": self._clock,
            "diambil_pada": None,
            "worker": None,
        }

    def resubmit(self, kandidat_id: int, sumber: str, data: bytes, nama_file: str) -> None:
        with self._lock:
            self.candidates[kandidat_id].update(status="antre", sumber=sumber, error=None)
            self._put(kandidat_id, data, nama_file)

    def claim_job(self, worker: str) -> Job | None:
        with self._lock:
            ready = sorted(
                (q["tersedia_pada"], cid)
                for cid, q in self.queue.items()
                if q["diambil_pada"] is None and q["tersedia_pada"] <= self._clock
            )
            if not ready:
                return None
            cid = ready[0][1]
            q = self.queue[cid]
            q.update(diambil_pada=self._clock, worker=worker, percobaan=q["percobaan"] + 1)
            cand = self.candidates[cid]
            cand["status"] = "sedang diproses"
        return Job(cid, cand["lowongan_id"], cand["sumber"], q["nama_file"], q["berkas"],
                   q["percobaan"])  # fmt: skip

    def requeue_job(self, kandidat_id: int, delay_seconds: float, note: str) -> None:
        with self._lock:
            self.queue[kandidat_id].update(
                diambil_pada=None, worker=None,
                tersedia_pada=self._clock + timedelta(seconds=delay_seconds),
            )  # fmt: skip
            self.candidates[kandidat_id].update(status="antre", error=note)

    def advance(self, seconds: float) -> None:
        """Majukan jam (test jeda Retry-After)."""
        self._clock += timedelta(seconds=seconds)

    def recover_stale(self, older_than_seconds: float) -> int:
        limit = self._clock - timedelta(seconds=older_than_seconds)
        ids = [cid for cid, q in self.queue.items()
               if q["diambil_pada"] is not None and q["diambil_pada"] < limit]  # fmt: skip
        for cid in ids:
            self.queue[cid].update(diambil_pada=None, worker=None)
            self.candidates[cid].update(
                status="antre", error="dikembalikan ke antrean setelah restart"
            )
        for cid, cand in self.candidates.items():
            if cand["status"] == "sedang diproses" and cid not in self.queue:
                cand.update(status="gagal", error="terputus saat restart; kirim ulang berkasnya")
        return len(ids)

    def queued_folder_files(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for cid, q in sorted(self.queue.items()):
            cand = self.candidates[cid]
            if cand["sumber"] == "folder":
                out.setdefault(cand["lowongan_id"], []).append(q["nama_file"])
        return {k: sorted(v) for k, v in out.items()}

    def job_status(self, kandidat_id: int) -> dict | None:
        cand = self.candidates.get(kandidat_id)
        if cand is None:
            return None
        q = self.queue.get(kandidat_id) or {}
        skor = self.rows.get(kandidat_id, {}).get("skor") or {}
        return {"kandidat_id": kandidat_id, "status": cand["status"], "error": cand["error"],
                "percobaan": q.get("percobaan"), "tersedia_pada": q.get("tersedia_pada"),
                "total": skor.get("total"), "kategori": skor.get("kategori"),
                "tanda": skor.get("tanda")}  # fmt: skip

    def save_success(self, kandidat_id: int, nama_file: str, result: PipelineResult) -> None:
        rows = json.loads(json.dumps(result_rows(nama_file, result), default=str))
        self.rows[kandidat_id] = rows
        self.personal[kandidat_id] = rows[PERSONAL_TABLE]
        self.results[kandidat_id] = result
        self.candidates[kandidat_id].update(status="selesai", error=None, bahasa_cv=result.language)
        self.queue.pop(kandidat_id, None)

    def save_failure(self, kandidat_id: int, error: str, steps: list[StepLog]) -> None:
        self.candidates[kandidat_id].update(status="gagal", error=error)
        self.queue.pop(kandidat_id, None)
        self.steps.setdefault(kandidat_id, []).extend(steps)

    def save_steps(self, kandidat_id: int, steps: list[StepLog]) -> None:
        self.steps.setdefault(kandidat_id, []).extend(steps)

    def failure_notified(self, kandidat_id: int) -> bool:
        return any(s.langkah == "notifikasi_gagal" and s.status == "ok"
                   for s in self.steps.get(kandidat_id, []))  # fmt: skip

    # ------------------------------------------------------------ dashboard

    def list_candidates(self) -> list[dict]:
        out = []
        for cid, cand in self.candidates.items():
            rows = self.rows.get(cid, {})
            skor = rows.get("skor") or {}
            history = [d for d in self.decisions if d["kandidat_id"] == cid]
            out.append({
                **cand, "nama": rows.get(PERSONAL_TABLE, {}).get("nama"),
                "nama_file": rows.get(PERSONAL_TABLE, {}).get("nama_file"),
                "total": skor.get("total"), "kategori": skor.get("kategori"),
                "tanda": skor.get("tanda"), "gerbang": skor.get("gerbang"),
                "alasan": skor.get("alasan"),
                "layout": (rows.get("ekstraksi") or {}).get("layout"),
                "keputusan": _jsonish(history[-1]) if history else None,
                **{k: (self.queue.get(cid) or {}).get(k)
                   for k in ("percobaan", "tersedia_pada", "worker")},
            })  # fmt: skip
        return out

    def get_candidate(self, kandidat_id: int) -> dict | None:
        cand = self.candidates.get(kandidat_id)
        if cand is None:
            return None
        rows = self.rows.get(kandidat_id, {})
        return {
            "kandidat": cand, "kriteria": CRITERIA, "pribadi": rows.get(PERSONAL_TABLE),
            "ekstraksi": rows.get("ekstraksi"), "penilaian": rows.get("penilaian"),
            "skor": rows.get("skor"),
            "keputusan": [d for d in self.decisions if d["kandidat_id"] == kandidat_id],
        }  # fmt: skip

    def add_decision(self, kandidat_id: int, decision: dict) -> None:
        if not decision["alasan"].strip():  # meniru CHECK di database
            raise ValueError("alasan kosong")
        self.decisions.append({**decision, "kandidat_id": kandidat_id, "dibuat_pada": self._now()})

    def list_vacancies(self) -> list[dict]:
        return [{"id": "junior_architect", "nama": CRITERIA.lowongan, "kriteria": CRITERIA,
                 "diperbarui": self._clock}]  # fmt: skip

    # ------------------------------------------------------------ hapus data

    def deletion_target(self, kandidat_id: int) -> dict | None:
        cand = self.candidates.get(kandidat_id)
        if cand is None:
            return None
        rows = self.rows.get(kandidat_id, {})
        return {
            "id": kandidat_id, "lowongan_id": cand["lowongan_id"], "status": cand["status"],
            "file_sha256": cand["file_sha256"],
            "teks_tersamar": (rows.get("ekstraksi") or {}).get("teks_tersamar"),
            "nama_file": (rows.get(PERSONAL_TABLE) or {}).get("nama_file"),
        }  # fmt: skip

    def has_original_file(self, kandidat_id: int) -> bool:
        return kandidat_id in self.originals

    def original_file(self, kandidat_id: int) -> bytes | None:
        return self.originals.get(kandidat_id)

    def delete_candidate(self, kandidat_id: int, oleh: str, alasan: str, jenis: str) -> bool:
        if not oleh.strip() or not alasan.strip() or jenis not in ("manual", "retensi"):
            raise ValueError("audit tidak valid")  # meniru CHECK di database
        cand = self.candidates.pop(kandidat_id, None)
        if cand is None:
            return False
        for store in (self.rows, self.personal, self.results, self.steps, self.queue,
                      self.originals):  # fmt: skip
            store.pop(kandidat_id, None)
        self.decisions = [d for d in self.decisions if d["kandidat_id"] != kandidat_id]
        self.deletions.append({
            "kandidat_id": kandidat_id, "lowongan_id": cand["lowongan_id"],
            "dihapus_pada": self._now(), "oleh": oleh, "alasan": alasan, "jenis": jenis,
        })  # fmt: skip
        return True

    def candidates_without_language(self) -> list[tuple[int, str]]:
        return [
            (cid, self.rows[cid]["ekstraksi"]["teks_tersamar"])
            for cid, c in sorted(self.candidates.items())
            if c.get("bahasa_cv") is None and "ekstraksi" in self.rows.get(cid, {})
        ]

    def set_language(self, kandidat_id: int, bahasa: str) -> None:
        self.candidates[kandidat_id]["bahasa_cv"] = bahasa

    def expired_candidates(self, days: int) -> list[int]:
        limit = self._clock - timedelta(days=days)
        return sorted(cid for cid, c in self.candidates.items() if c["diterima_pada"] < limit)


def _jsonish(decision: dict) -> dict:
    """row_to_json di Postgres mengembalikan waktu sebagai teks ISO."""
    return {**decision, "dibuat_pada": decision["dibuat_pada"].isoformat()}
