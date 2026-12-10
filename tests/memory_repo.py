"""Repositori memori untuk test API dan dashboard.

Menyimpan baris lewat `screening.db.result_rows` (fungsi yang sama dengan Postgres),
lalu dibulatkan lewat JSON supaya bentuknya sama dengan hasil kolom json/jsonb.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from screening.db import PERSONAL_TABLE, result_rows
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

    def create_candidate(self, lowongan_id: str, sumber: str, file_sha256: str) -> int:
        cid = len(self.candidates) + 1
        self.candidates[cid] = {
            "id": cid, "lowongan_id": lowongan_id, "sumber": sumber, "file_sha256": file_sha256,
            "diterima_pada": self._now(), "status": "diproses", "error": None,
        }  # fmt: skip
        return cid

    def restart_candidate(self, kandidat_id: int, sumber: str) -> None:
        self.candidates[kandidat_id].update(status="diproses", sumber=sumber, error=None)

    def save_success(self, kandidat_id: int, nama_file: str, result: PipelineResult) -> None:
        rows = json.loads(json.dumps(result_rows(nama_file, result), default=str))
        self.rows[kandidat_id] = rows
        self.personal[kandidat_id] = rows[PERSONAL_TABLE]
        self.results[kandidat_id] = result
        self.candidates[kandidat_id].update(status="selesai", error=None)

    def save_failure(self, kandidat_id: int, error: str, steps: list[StepLog]) -> None:
        self.candidates[kandidat_id].update(status="gagal", error=error)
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
                "total": skor.get("total"), "kategori": skor.get("kategori"),
                "tanda": skor.get("tanda"), "gerbang": skor.get("gerbang"),
                "alasan": skor.get("alasan"),
                "keputusan": _jsonish(history[-1]) if history else None,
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


def _jsonish(decision: dict) -> dict:
    """row_to_json di Postgres mengembalikan waktu sebagai teks ISO."""
    return {**decision, "dibuat_pada": decision["dibuat_pada"].isoformat()}
