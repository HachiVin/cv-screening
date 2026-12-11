"""Model Pydantic untuk hasil ekstraksi CV.

Hanya fakta yang tertulis di CV; tidak ada penilaian terhadap lowongan.
Nama kolom mengikuti spesifikasi tahap 3 (bahasa Indonesia) karena kolom ini
juga menjadi kunci JSON yang diminta dari LLM.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

PRESENT = "present"
_YEAR_MONTH = re.compile(r"^(\d{4})(?:-(\d{2}))?$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Education(_Strict):
    """Satu riwayat pendidikan."""

    jenjang: Literal["SMA", "SMK", "D3", "S1", "S2", "lainnya"] | None
    jurusan: str | None
    institusi: str | None
    tahun_mulai: int | None = Field(ge=1950, le=2100)
    tahun_selesai: int | None = Field(ge=1950, le=2100)
    status: Literal["lulus", "masih_kuliah", "perkiraan_lulus", "tidak_diketahui"]
    kutipan: str = Field(min_length=3)


class Experience(_Strict):
    """Satu riwayat kerja. Tanggal 'YYYY-MM', 'YYYY' (hanya tahun), atau 'present'."""

    jabatan: str | None
    perusahaan: str | None
    jenis: Literal["penuh_waktu", "freelance", "magang", "tidak_diketahui"]
    mulai: str | None
    selesai: str | None
    deskripsi: str | None
    kutipan: str = Field(min_length=3)

    @field_validator("mulai")
    @classmethod
    def _check_start(cls, value: str | None) -> str | None:
        return _validate_date(value, allow_present=False)

    @field_validator("selesai")
    @classmethod
    def _check_end(cls, value: str | None) -> str | None:
        return _validate_date(value, allow_present=True)

    @computed_field
    @property
    def presisi_mulai(self) -> Literal["bulan", "tahun"] | None:
        """'tahun' bila CV hanya menyebut tahun mulai."""
        return _precision(self.mulai)

    @computed_field
    @property
    def presisi_selesai(self) -> Literal["bulan", "tahun"] | None:
        """'tahun' bila CV hanya menyebut tahun selesai."""
        return _precision(self.selesai)


def _validate_date(value: str | None, allow_present: bool) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if value.lower() == PRESENT:
        if allow_present:
            return PRESENT
        raise ValueError("'present' hanya boleh untuk tanggal selesai")
    match = _YEAR_MONTH.match(value)
    if not match:
        raise ValueError(f"format tanggal harus YYYY-MM, YYYY, atau 'present': {value!r}")
    if match.group(2) and not 1 <= int(match.group(2)) <= 12:
        raise ValueError(f"bulan tidak valid: {value!r}")
    return value


def _precision(value: str | None) -> Literal["bulan", "tahun"] | None:
    if value is None or value == PRESENT:
        return None
    return "bulan" if "-" in value else "tahun"


class ExperienceClaim(_Strict):
    """Klaim lama pengalaman yang ditulis kandidat, misalnya '10 years of experience'."""

    tahun: float = Field(gt=0, le=60)
    kutipan: str = Field(min_length=3)


class CvExtraction(_Strict):
    """Data terstruktur dari satu CV. Kolom yang tidak disebut CV: [] atau null."""

    education: list[Education] = Field(default_factory=list)
    experiences: list[Experience] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    skills_lain: list[str] = Field(default_factory=list)
    bahasa: list[str] = Field(default_factory=list)
    sertifikasi: list[str] = Field(default_factory=list)
    klaim_lama_pengalaman: ExperienceClaim | None = None


# ---------------------------------------------------------------- penilaian (tahap 4)

RelevanceLabel = Literal["relevan", "sebagian", "tidak"]


class JobRelevance(_Strict):
    """Label relevansi satu pekerjaan dari LLM (PRD 6.2)."""

    index: int = Field(ge=0)
    label: RelevanceLabel
    alasan: str
    kutipan: str = Field(min_length=3)


class CompetencyRating(_Strict):
    """Nilai rubrik satu kompetensi dari LLM (PRD 5.2)."""

    id: str
    nilai: Literal[0, 1, 2]
    alasan: str
    kutipan: str | None = None

    @model_validator(mode="after")
    def _quote_required(self) -> CompetencyRating:
        if self.nilai > 0 and not (self.kutipan and self.kutipan.strip()):
            raise ValueError("nilai > 0 wajib menyertakan kutipan")
        return self


class Assessment(_Strict):
    """Jawaban LLM untuk penilaian: label tiap pekerjaan dan nilai tiap kompetensi."""

    pekerjaan: list[JobRelevance]
    kompetensi: list[CompetencyRating]


class QuoteAnswer(_Strict):
    """Jawaban LLM saat kutipan diulang (screening/quote_retry.py)."""

    kutipan: str | None


# ---------------------------------------------------------------- kriteria lowongan


class ToolWeight(_Strict):
    bobot: float = Field(ge=0)
    alias: list[str]


class MajorClass(_Strict):
    skor: float = Field(ge=0, le=100)
    kata_kunci: list[str]


class Majors(_Strict):
    sesuai_penuh: MajorClass
    terkait: MajorClass
    lainnya_skor: float = Field(ge=0, le=100)


class Competency(_Strict):
    id: str
    nama: str


class Criteria(BaseModel):
    """Kriteria lowongan dari criteria/*.json. Semua angka dibaca dari file, bukan kode."""

    lowongan: str
    tanggung_jawab: list[str]
    relevansi: dict[RelevanceLabel, str]
    gerbang: dict[str, dict[str, float]]
    bobot: dict[Literal["pengalaman", "kompetensi", "tools", "pendidikan"], float]
    pengalaman: dict[Literal["bulan_untuk_nilai_penuh", "faktor_sebagian"], float]
    kompetensi: list[Competency]
    rubrik: dict[str, str]
    nilai_kompetensi_maks: int
    tools: dict[str, ToolWeight]
    tools_lain_alias: dict[str, list[str]]
    # Faktor bobot tool menurut sumber bukti (PRD 5.2); tidak disebut = 0.
    tools_faktor_bukti: dict[Literal["pengalaman", "skill"], float]
    jurusan: Majors
    kategori: dict[Literal["shortlist_min_skor", "tidak_lolos_di_bawah_skor"], float]
    # Lebar zona dekat ambang kategori (PRD 5.3): variasi skor antar-run yang terukur.
    # 0 = zona nonaktif. Hanya dipakai kode penilaian.
    zona_ambang: float = Field(default=0.0, ge=0)
    tanda: dict[str, Any]
    # Hanya untuk tampilan (halaman kriteria); tidak dipakai di prompt maupun hitungan.
    bidang_terkait: str | None = None
    atribut_tidak_dinilai: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_weights(self) -> Criteria:
        if abs(sum(self.bobot.values()) - 100) > 1e-6:
            raise ValueError("jumlah bobot komponen harus 100")
        return self


DISPLAY_ONLY_FIELDS = {"bidang_terkait", "atribut_tidak_dinilai"}
# Kolom kriteria yang hanya dipakai kode penilaian (tidak masuk prompt LLM). Tidak ikut
# kunci cache penilaian, supaya mengubahnya tidak memicu panggilan LLM ulang.
SCORING_ONLY_FIELDS = {"tools_faktor_bukti", "zona_ambang"}


def load_criteria(path: str | Path) -> Criteria:
    """Baca dan validasi file kriteria lowongan."""
    return Criteria.model_validate_json(Path(path).read_text(encoding="utf-8"))
