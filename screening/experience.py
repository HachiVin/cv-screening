"""Hitung lama pengalaman per label relevansi (PRD 6.1). Kode murni, tanpa LLM.

Aturan:
- Bulan dihitung inklusif: Sep 2022 - Des 2022 = 4 bulan (sama dengan cara Jobstreet).
- "present" dihitung sampai bulan tanggal pemrosesan. Tanggal setelah itu dipotong.
- Satu bulan kalender hanya dihitung sekali. Bila beberapa pekerjaan jatuh di bulan
  yang sama, bulan itu mengikuti label tertinggi (relevan > sebagian > tidak).
  Jumlah bulan yang tumpang tindih dilaporkan terpisah.
- Presisi tahun (CV hanya menulis tahun) dihitung konservatif, hanya bulan yang pasti:
  tahun mulai Y dianggap mulai Desember Y, tahun selesai Y dianggap selesai Januari Y.
  Contoh "2021 - 2023" = Des 2021 s.d. Jan 2023 = 14 bulan. Bulan lain di tahun itu
  tidak pasti, jadi tidak dihitung dan dicatat (PRD 6.1). Bila mulai dan selesai di tahun
  yang sama dan salah satunya hanya tahun ("2021 - 2021", "2021 - 2021-05"), dihitung
  1 bulan.
- Tanpa tanggal mulai, atau tanpa tanggal selesai (dan bukan "present"): pekerjaan itu
  tidak dihitung dan dicatat.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

LABEL_RANK = {"relevan": 3, "sebagian": 2, "tidak": 1}
PRESENT = "present"


@dataclass(frozen=True)
class LabeledJob:
    """Satu pekerjaan dengan label relevansinya."""

    name: str
    label: str
    start: str | None  # "YYYY-MM" atau "YYYY"
    end: str | None  # "YYYY-MM", "YYYY", atau "present"


@dataclass
class ExperienceMonths:
    """Hasil hitung bulan setelah penggabungan."""

    relevan: int = 0
    sebagian: int = 0
    tidak: int = 0
    total: int = 0  # semua bulan kerja (label apa pun), satu bulan dihitung sekali
    overlap: int = 0  # bulan yang diisi lebih dari satu pekerjaan
    uncertain: int = 0  # bulan tidak dihitung karena presisi tahun
    notes: list[str] = field(default_factory=list)


def month_index(year: int, month: int) -> int:
    """Nomor bulan berurutan (untuk aritmetika bulan)."""
    return year * 12 + (month - 1)


def resolve_period(job: LabeledJob, today: date, notes: list[str]) -> tuple[range, int] | None:
    """Ubah tanggal pekerjaan menjadi rentang nomor bulan (inklusif).

    Mengembalikan (rentang, jumlah bulan tidak pasti) atau None bila tidak dihitung.
    """
    now = month_index(today.year, today.month)
    if job.start is None or job.end is None:
        notes.append(f"{job.name}: tanggal mulai/selesai tidak jelas, tidak dihitung")
        return None
    start, start_uncertain = _start_month(job.start)
    end, end_uncertain = (now, 0) if job.end == PRESENT else _end_month(job.end)
    if end < start and job.end != PRESENT and job.start[:4] == job.end[:4]:
        # tahun sama dengan presisi tahun di salah satu sisi: hanya 1 bulan yang pasti
        start, end = (end, end) if _is_year(job.start) else (start, start)
    end = min(end, now)
    if end < start:
        notes.append(
            f"{job.name}: tanggal selesai sebelum mulai atau di masa depan, tidak dihitung"
        )
        return None
    uncertain = start_uncertain + end_uncertain
    if uncertain:
        notes.append(f"{job.name}: hanya tahun yang tertulis, {uncertain} bulan tidak pasti")
    return range(start, end + 1), uncertain


def _is_year(value: str) -> bool:
    return len(value) == 4


def _start_month(value: str) -> tuple[int, int]:
    year = int(value[:4])
    if _is_year(value):
        return month_index(year, 12), 11
    return month_index(year, int(value[5:7])), 0


def _end_month(value: str) -> tuple[int, int]:
    year = int(value[:4])
    if _is_year(value):
        return month_index(year, 1), 11
    return month_index(year, int(value[5:7])), 0


def count_months(jobs: list[LabeledJob], today: date) -> ExperienceMonths:
    """Hitung bulan per label: satu bulan sekali, mengikuti label tertinggi."""
    result = ExperienceMonths()
    best: dict[int, int] = {}  # nomor bulan -> peringkat label tertinggi
    coverage: dict[int, int] = {}  # nomor bulan -> jumlah pekerjaan
    for job in jobs:
        resolved = resolve_period(job, today, result.notes)
        if resolved is None:
            continue
        months, uncertain = resolved
        result.uncertain += uncertain
        rank = LABEL_RANK[job.label]
        for month in months:
            best[month] = max(best.get(month, 0), rank)
            coverage[month] = coverage.get(month, 0) + 1
    by_rank = {rank: 0 for rank in LABEL_RANK.values()}
    for rank in best.values():
        by_rank[rank] += 1
    result.relevan = by_rank[LABEL_RANK["relevan"]]
    result.sebagian = by_rank[LABEL_RANK["sebagian"]]
    result.tidak = by_rank[LABEL_RANK["tidak"]]
    result.total = len(best)
    result.overlap = sum(1 for n in coverage.values() if n > 1)
    return result
