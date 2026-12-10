"""Model Pydantic untuk hasil ekstraksi CV.

Hanya fakta yang tertulis di CV; tidak ada penilaian terhadap lowongan.
Nama kolom mengikuti spesifikasi tahap 3 (bahasa Indonesia) karena kolom ini
juga menjadi kunci JSON yang diminta dari LLM.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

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
