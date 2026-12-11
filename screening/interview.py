"""Pertanyaan wawancara yang disarankan, dari TEMPLATE per jenis tanda (tanpa LLM).

Setiap tanda yang punya template menghasilkan pertanyaan yang menyebut jabatan dan
perusahaan terkait bila tanda itu menunjuk satu pekerjaan. Pertanyaan tidak
mengubah skor atau kategori; isinya hanya bahan wawancara untuk HR.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class JobRef:
    """Satu pekerjaan dari CV beserta label relevansinya."""

    jabatan: str | None
    perusahaan: str | None
    mulai: str | None
    selesai: str | None
    label: str | None = None

    @property
    def place(self) -> str:
        """'posisi X di Y' (bagian yang tidak tertulis dilewati)."""
        text = f"posisi {self.jabatan or 'yang tertulis'}"
        return f"{text} di {self.perusahaan}" if self.perusahaan else text

    @property
    def period(self) -> str:
        end = "sekarang" if self.selesai == "present" else (self.selesai or "?")
        return f"{self.mulai or '?'} s.d. {end}"


@dataclass(frozen=True)
class Question:
    """Satu pertanyaan: jenis template dan teksnya."""

    jenis: str
    teks: str


@dataclass(frozen=True)
class Context:
    """Data yang dipakai template selain teks tanda."""

    jobs: list[JobRef]
    competency_names: dict[str, str]
    competency_values: dict[str, int] = field(default_factory=dict)  # nilai akhir 0/1/2


def jobs_from_result(experiences: list, labels: list[str]) -> list[JobRef]:
    """JobRef dari model ekstraksi (pipeline)."""
    return [
        JobRef(e.jabatan, e.perusahaan, e.mulai, e.selesai, labels[i] if i < len(labels) else None)
        for i, e in enumerate(experiences)
    ]


def jobs_from_stored(ekstraksi: dict | None, penilaian: dict | None) -> list[JobRef]:
    """JobRef dari baris tersimpan (dashboard, CSV)."""
    labels = {x["index"]: x["label"] for x in (penilaian or {}).get("label", [])}
    experiences = ((ekstraksi or {}).get("data") or {}).get("experiences", [])
    return [
        JobRef(
            e.get("jabatan"), e.get("perusahaan"), e.get("mulai"), e.get("selesai"), labels.get(i)
        )  # fmt: skip
        for i, e in enumerate(experiences)
    ]


def _job(flag: str, ctx: Context) -> JobRef | None:
    """Pekerjaan yang ditunjuk tanda lewat '#<indeks>'."""
    match = re.search(r"#(\d+)", flag)
    if match and int(match.group(1)) < len(ctx.jobs):
        return ctx.jobs[int(match.group(1))]
    return None


# ---------------------------------------------------------------- template


def ask_design_build(flag: str, ctx: Context) -> list[str]:
    jobs = [j for j in ctx.jobs if j.label == "sebagian"] or [None]
    return [
        f"Di {job.place}, apakah Anda terlibat sampai tahap konstruksi/pengawasan? "
        "Ceritakan satu proyeknya."
        if job
        else "Apakah Anda pernah terlibat sampai tahap konstruksi/pengawasan? "
        "Ceritakan satu proyeknya, termasuk posisi dan perusahaannya."
        for job in jobs
    ]


def ask_claim(flag: str, ctx: Context) -> list[str]:
    match = re.search(r"klaim ([\d.,]+) tahun.*\((\d+) bulan", flag)
    claim, months = (match.group(1), match.group(2)) if match else ("?", "?")
    return [
        f"CV menyebut pengalaman {claim} tahun, sedangkan riwayat kerja yang tertulis "
        f"{months} bulan. Pengalaman apa yang belum tercantum (posisi, perusahaan, periode)?"
    ]


def ask_project_date(flag: str, ctx: Context) -> list[str]:
    job = _job(flag, ctx)
    match = re.search(r"menyebut tahun ([\d, ]+)", flag)
    years = match.group(1).strip() if match else "lain"
    where = f"{job.place} ({job.period})" if job else "pekerjaan ini"
    return [
        f"Di {where}, CV menyebut proyek tahun {years}. Proyek itu dikerjakan kapan, "
        "di perusahaan mana, dan apa peran Anda?"
    ]


def ask_education(flag: str, ctx: Context) -> list[str]:
    match = re.search(r"status pendidikan: (.+?) \((.*)\)$", flag)
    status, major = (match.group(1), match.group(2)) if match else ("belum selesai", "")
    subject = f"Pendidikan {major}" if major and major != "None" else "Pendidikan Anda"
    return [
        f"{subject} tertulis {status}. Kapan perkiraan lulus, dan bagaimana jadwal kuliah "
        "bila bekerja penuh waktu?"
    ]


def ask_graduation_passed(flag: str, ctx: Context) -> list[str]:
    return ["Apakah Anda sudah lulus? Mohon lampirkan ijazah atau surat keterangan lulus."]


def ask_borderline(flag: str, ctx: Context) -> list[str]:
    job = _job(flag, ctx)
    where = job.place if job else "pekerjaan yang dinilai tidak relevan"
    return [
        f"Di {where}, apa saja pekerjaan desain atau pembangunan yang Anda tangani? "
        "Sebutkan satu proyek dan peran Anda."
    ]


def ask_quote(flag: str, ctx: Context) -> list[str]:
    competency = re.search(r"kutipan kompetensi '([^']+)'", flag)
    if competency:
        name = ctx.competency_names.get(competency.group(1), competency.group(1))
        return [
            f"Ceritakan contoh nyata {name.lower()} yang pernah Anda kerjakan: di posisi dan "
            "perusahaan mana, dan apa hasilnya?"
        ]
    job = _job(flag, ctx)
    where = job.place if job else "pekerjaan ini"
    return [f"Di {where}, apa tugas utama Anda? Ceritakan satu proyek yang Anda tangani."]


def ask_threshold_zone(flag: str, ctx: Context) -> list[str]:
    """Skor dekat ambang: minta contoh konkret untuk kompetensi bernilai paling rendah
    (maks. 2), karena satu tingkat kompetensi bisa mengubah kategori."""
    weak = sorted((v, k) for k, v in ctx.competency_values.items() if v < 2)[:2]
    names = [ctx.competency_names.get(k, k).lower() for _, k in weak]
    if not names:
        return [
            "Ceritakan satu proyek yang paling mewakili pekerjaan Anda: di posisi dan "
            "perusahaan mana, apa peran Anda, dan apa hasilnya?"
        ]
    return [
        f"Ceritakan contoh nyata {' dan '.join(names)} yang pernah Anda kerjakan: di posisi "
        "dan perusahaan mana, apa peran Anda, dan apa hasilnya?"
    ]


def ask_year_only(flag: str, ctx: Context) -> list[str]:
    job = _job(flag, ctx)
    where = f"{job.place} ({job.period})" if job else "salah satu pekerjaan"
    return [f"Untuk {where}, CV hanya mencantumkan tahun. Bulan berapa Anda mulai dan selesai?"]


def ask_availability(flag: str, ctx: Context) -> list[str]:
    current = next((j for j in ctx.jobs if j.selesai == "present"), None)
    notice = f" di {current.place}" if current else ""
    return [
        "Kapan Anda bisa mulai bergabung, dan berapa lama masa pemberitahuan"
        f"{notice} yang harus dijalani?"
    ]


# (jenis, penanda di teks tanda, template). Urutan = prioritas di notifikasi.
TEMPLATES: list[tuple[str, tuple[str, ...], Callable[[str, Context], list[str]]]] = [
    ("design_build", ("design & build belum terbukti",), ask_design_build),
    ("ambang", ("gerbang di ambang batas",), ask_borderline),
    ("zona_skor", ("skor di dekat ambang", "hampir shortlist"), ask_threshold_zone),
    ("klaim", ("klaim ",), ask_claim),
    ("tanggal_proyek", ("tanggal proyek di luar",), ask_project_date),
    ("kutipan", ("tidak ditemukan di cv",), ask_quote),
    ("lulus_lewat", ("perkiraan lulus sudah lewat",), ask_graduation_passed),
    ("pendidikan", ("status pendidikan",), ask_education),
    ("periode_tahun", ("hanya tahun yang tertulis",), ask_year_only),
    ("ketersediaan", ("ketersediaan bergabung",), ask_availability),
]
ROUTINE_KINDS = ("ketersediaan",)  # dimiliki semua kandidat; tidak ikut notifikasi


def suggest_questions(
    flags: list[str], jobs: list[JobRef], competency_names: dict[str, str] | None = None,
    competency_values: dict[str, int] | None = None,
) -> list[Question]:  # fmt: skip
    """Pertanyaan untuk semua tanda yang punya template, diurutkan menurut prioritas.
    `competency_values`: nilai akhir per kompetensi (untuk tanda zona skor)."""
    ctx = Context(jobs, competency_names or {}, competency_values or {})
    out: list[Question] = []
    for kind, needles, template in TEMPLATES:
        for flag in flags:
            if any(n in flag.lower() for n in needles):
                out.extend(Question(kind, t) for t in template(flag, ctx))
    return list({q.teks: q for q in out}.values())  # buang duplikat, urutan tetap


def top_questions(questions: list[Question], limit: int = 3) -> list[str]:
    """Maksimal `limit` pertanyaan untuk notifikasi, tanpa konfirmasi rutin.

    Pertama satu pertanyaan per jenis (urutan prioritas), lalu sisanya, supaya satu
    jenis dengan banyak pekerjaan tidak menutupi jenis lain.
    """
    special = [q for q in questions if q.jenis not in ROUTINE_KINDS]
    first: dict[str, Question] = {}
    for q in special:
        first.setdefault(q.jenis, q)
    ordered = list(first.values()) + [q for q in special if q not in first.values()]
    return [q.teks for q in ordered[:limit]]
