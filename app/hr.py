"""Bahasa HR untuk TAMPILAN dashboard (tanpa LLM; semua dari template oleh kode).

Kode, nama field, PRD, dan EVALUASI tetap memakai istilah lama (gerbang, relevan/sebagian,
tanda, zona ambang, kutipan). Modul ini hanya menerjemahkan hasil tersimpan menjadi
kalimat untuk HR non-teknis: tidak ada yang mengubah skor, kategori, atau tanda.
"""

from __future__ import annotations

import re

from app.views import flag_kind
from screening.scoring import FAIL, PASS, REVIEW, is_routine_flag
from screening.tool_evidence import ABSENT, EXPERIENCE, SKILL

# ---------------------------------------------------------------- angka dan teks


def fmt_score(value: float | None) -> str:
    """80 -> '80,0' (skor: satu desimal, koma)."""
    return "-" if value is None else f"{value:.1f}".replace(".", ",")


def fmt_pct(value: float | None) -> str:
    """20.0 -> '20%' (persentase tanpa desimal)."""
    return "-" if value is None else f"{round(value):d}%"


def fmt_num(value: float | None) -> str:
    """47.5 -> '47,5'; 24.0 -> '24'."""
    return "-" if value is None else f"{value:g}".replace(".", ",")


LOOSE_DASH = re.compile(r"\s*[-–]\s+|\s+[-–]\s*")  # strip berspasi; "Semi-Senior" tetap


def title_case(text: str | None) -> str:
    """Huruf kapital di awal kata (tampilan saja). Singkatan pendek (QC, BIM) dan kata
    berangka (3D) dibiarkan."""
    words = []
    text = LOOSE_DASH.sub(" – ", text or "")  # "Drafter- Testing" -> "Drafter – Testing"
    for word in text.split():
        letters = "".join(c for c in word if c.isalpha())
        if any(c.isdigit() for c in word) or (letters.isupper() and len(letters) <= 3):
            words.append(word)
            continue
        words.append("-".join(_capitalize(part) for part in word.split("-")))
    return " ".join(words) or "-"


NO_TITLE = "Jabatan tidak tertulis"


def job_title(text: str | None) -> str:
    """Jabatan untuk tampilan; kosong atau "-" menjadi "Jabatan tidak tertulis"."""
    return NO_TITLE if (text or "").strip() in ("", "-") else title_case(text)


def sentence_case(text: str | None) -> str:
    """Huruf pertama kapital (tampilan saja), sisanya apa adanya."""
    text = (text or "").strip()
    return text[:1].upper() + text[1:]


def _capitalize(word: str) -> str:
    first = next((i for i, c in enumerate(word) if c.isalpha()), 0)
    return word[:first] + word[first:].capitalize()


def join_id(items: list[str]) -> str:
    """['A', 'B', 'C'] -> 'A, B, dan C'."""
    items = [i for i in items if i]
    if len(items) <= 2:
        return " dan ".join(items)
    return ", ".join(items[:-1]) + ", dan " + items[-1]


_MONTHS = "Jan Feb Mar Apr Mei Jun Jul Agu Sep Okt Nov Des".split()


def _date(value: str | None) -> str:
    if not value:
        return "?"
    if value == "present":
        return "sekarang"
    match = re.fullmatch(r"(\d{4})-(\d{2})", value)
    return f"{_MONTHS[int(match.group(2)) - 1]} {match.group(1)}" if match else value


def period_text(start: str | None, end: str | None) -> str:
    """('2023-09', 'present') -> 'Sep 2023 – sekarang'."""
    return f"{_date(start)} – {_date(end)}"


def job_type(value: str | None) -> str:
    """Jenis pekerjaan; 'tidak diketahui' disembunyikan."""
    if not value or value == "tidak_diketahui":
        return ""
    return value.replace("_", " ")


# ---------------------------------------------------------------- label HR

RELEVANCE = {"relevan": "Desain & konstruksi", "sebagian": "Desain saja", "tidak": "Tidak terkait"}
GATE_NAMES = {"pengalaman": "Pengalaman desain & konstruksi", "jurusan": "Jurusan"}
GATE_STATUS = {PASS: "Terpenuhi", REVIEW: "Perlu ditinjau", FAIL: "Tidak terpenuhi"}
TOOL_STATUS = {EXPERIENCE: "Dipakai di pekerjaan", SKILL: "Hanya di daftar skill",
               ABSENT: "Tidak disebut"}  # fmt: skip
# CV gagal diproses, untuk HR: (kenapa gagal, saran). Kunci = nama jenis error.
RESEND_LATER = "Kirim ulang CV yang sama lewat form lamaran beberapa saat lagi."
FAILURE_TEXT = {
    "InvalidPdfError": ("Berkas tidak bisa dibaca.",
                        "Minta kandidat mengirim ulang CV dalam PDF."),
    "UnsupportedFormatError": ("Format berkas tidak didukung (hanya PDF atau DOCX).",
                               "Minta kandidat mengirim ulang CV dalam PDF."),
    "NeedsOcrError": ("CV berupa gambar dan teksnya tidak terbaca.",
                      "Minta kandidat mengirim CV dalam PDF yang teksnya bisa dipilih."),
    "RequestTooLargeError": ("CV terlalu panjang untuk dinilai otomatis.",
                             "Tinjau CV secara manual di berkas aslinya."),
    "QuotaExceededError": ("Layanan penilaian sedang penuh, CV belum sempat dinilai.",
                           RESEND_LATER),
    "AttemptsExhaustedError": ("Pemrosesan CV berulang kali terhenti.", RESEND_LATER),
    "DeadlineExceededError": ("Penilaian CV melebihi batas waktu.", RESEND_LATER),
}  # fmt: skip
FAILURE_DEFAULT = ("Terjadi kesalahan sistem saat memproses CV.",
                   "Kirim ulang CV; bila gagal lagi, hubungi tim teknis.")  # fmt: skip


def failure_text(error: str | None) -> tuple[str, str]:
    """(kenapa gagal, saran) dalam bahasa HR dari kolom error "NamaKelas: pesan"."""
    return FAILURE_TEXT.get((error or "").split(":", 1)[0], FAILURE_DEFAULT)


GROUP_LABELS = {"form": "Form", "folder": "Folder", "pdf": "PDF", "docx": "DOCX"}
QUEUE_STATUS = {"antre": "Menunggu", "sedang diproses": "Sedang diproses",
                "gagal": "Gagal diproses"}  # fmt: skip

# Jenis hal yang perlu dikonfirmasi, urut dari yang terpenting; judul maks. ~40 karakter.
TITLES = {
    "design_build": "Pengalaman konstruksi belum tertulis",
    "ambang": "Label satu pekerjaan menentukan hasil",
    "klaim": "Lama pengalaman tidak cocok",
    "zona_skor": "Skor mendekati batas",
    "kutipan_pekerjaan": "Bukti pekerjaan tidak ditemukan",
    "kutipan_kompetensi": "Bukti kompetensi tidak ditemukan",
    "tanggal_proyek": "Tahun proyek di luar masa kerja",
    "jabatan_saja": "Relevansi hanya dari nama jabatan",
    "lulus_lewat": "Perkiraan lulus sudah lewat",
    "pendidikan": "Pendidikan belum selesai",
    "periode_tahun": "Periode kerja hanya tahun",
    "overqualified": "Kemungkinan overqualified",
    "nama": "Nama tidak terbaca otomatis",
    "ocr": "CV hasil pindaian",
    "lainnya": "Perlu dicek",
}
# Label filter di daftar (kunci = jenis tanda di views.FLAG_KINDS).
FILTER_LABELS = {**{k: v for k, v in TITLES.items() if not k.startswith("kutipan_")},
                 "kutipan": "Bukti dari CV tidak ditemukan"}  # fmt: skip


def concern_kind(flag: str) -> str:
    """Jenis HR dari teks tanda; kutipan dipecah per pekerjaan/kompetensi."""
    kind = flag_kind(flag)
    if kind == "kutipan":
        return "kutipan_kompetensi" if "kutipan kompetensi" in flag.lower() else "kutipan_pekerjaan"
    return kind


def grouped_flags(flags: list[str]) -> dict[str, list[str]]:
    """Tanda non-rutin per jenis, urut dari yang terpenting."""
    groups: dict[str, list[str]] = {}
    for flag in flags:
        if not is_routine_flag(flag):
            groups.setdefault(concern_kind(flag), []).append(flag)
    order = list(TITLES)
    return dict(sorted(groups.items(), key=lambda item: order.index(item[0])))


def top_concern(flags: list[str]) -> dict:
    """Kolom "Perlu dikonfirmasi" di daftar: judul terpenting dan jumlah hal lain."""
    kinds = list(grouped_flags(flags))
    return {"judul": TITLES[kinds[0]] if kinds else "", "lainnya": max(len(kinds) - 1, 0)}
