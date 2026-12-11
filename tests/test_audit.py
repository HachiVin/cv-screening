"""Test halaman audit (app/audit.py) dan deteksi bahasa CV (screening/language.py)."""

from __future__ import annotations

import pytest

from app.audit import (
    MIN_SAMPLE,
    SMALL_SAMPLE_WARNING,
    agreement,
    audit_rows,
    audit_view,
    flag_distribution,
    group_stats,
)
from screening.language import UNKNOWN, backfill_languages, detect_language
from tests.memory_repo import MemoryRepo

EN = ("Designed residential houses and supervised construction on site with the contractor. "
      "Prepared working drawings, coordinated with suppliers and managed project schedules "
      "from concept until handover to the client.")  # fmt: skip
ID = ("Merancang rumah tinggal dan mengawasi pembangunan di lapangan bersama kontraktor. "
      "Menyusun gambar kerja, berkoordinasi dengan pemasok, dan mengelola jadwal proyek "
      "dari konsep sampai serah terima kepada klien.")  # fmt: skip


def row(i: int, kategori: str, total: float, *, bahasa: str = "en", sumber: str = "form",
        layout: str = "single_column", keputusan: dict | None = None,
        tanda: list[str] | None = None, status: str = "selesai") -> dict:  # fmt: skip
    return {"id": i, "status": status, "kategori": kategori, "total": total,
            "bahasa_cv": bahasa, "sumber": sumber, "layout": layout,
            "keputusan": keputusan, "tanda": tanda or []}  # fmt: skip


# ---------------------------------------------------------------- deteksi bahasa


def test_language_detection_is_deterministic_and_ignores_placeholders() -> None:
    assert [detect_language(EN) for _ in range(3)] == ["en"] * 3
    assert [detect_language(ID) for _ in range(3)] == ["id"] * 3
    assert detect_language("[NAMA]\n[EMAIL] [TELEPON]\n" + ID) == "id"
    assert detect_language("[NAMA] AutoCAD SketchUp") == UNKNOWN  # terlalu pendek
    assert detect_language("") == UNKNOWN


def test_backfill_fills_only_empty_rows_without_llm() -> None:
    repo = MemoryRepo()
    for i, text in ((1, EN), (2, ID), (3, EN)):
        repo.candidates[i] = {"id": i, "status": "selesai", "bahasa_cv": None}
        repo.rows[i] = {"ekstraksi": {"teks_tersamar": text}}
    repo.candidates[3]["bahasa_cv"] = "xx"  # sudah terisi: tidak disentuh
    assert backfill_languages(repo) == 2
    assert [repo.candidates[i]["bahasa_cv"] for i in (1, 2, 3)] == ["en", "id", "xx"]
    assert backfill_languages(repo) == 0  # aman dijalankan ulang


# ---------------------------------------------------------------- perhitungan


def test_group_stats_percentages_mean_and_format() -> None:
    rows = audit_rows([
        row(1, "Shortlist", 80.0), row(2, "Perlu ditinjau", 60.0, bahasa="id"),
        row(3, "Tidak lolos", 40.0), row(4, "Shortlist", 90.0, layout="docx"),
        row(5, "Shortlist", 99.0, status="gagal"),  # tidak dihitung
    ])  # fmt: skip
    by_lang = {g["grup"]: g for g in group_stats(rows, "bahasa")}
    assert set(by_lang) == {"Inggris", "Indonesia"}
    inggris = by_lang["Inggris"]
    assert inggris["n"] == 3 and inggris["rata_skor"] == 70.0
    assert inggris["persen"] == {"Shortlist": 66.7, "Perlu ditinjau": 0.0, "Tidak lolos": 33.3}
    assert {g["grup"]: g["n"] for g in group_stats(rows, "format")} == {"docx": 1, "pdf": 3}


@pytest.mark.parametrize(("n", "warned"), [(1, True), (MIN_SAMPLE - 1, True), (MIN_SAMPLE, False)])
def test_small_sample_warning_below_ten(n: int, warned: bool) -> None:
    rows = audit_rows([row(i, "Shortlist", 80.0) for i in range(n)])
    [group] = group_stats(rows, "sumber")
    assert group["peringatan"] == (SMALL_SAMPLE_WARNING if warned else None)
    view = audit_view([row(i, "Shortlist", 80.0) for i in range(n)])
    assert (view["peringatan_total"] is not None) == warned


def decision(keputusan: str, kategori_baru: str | None = None) -> dict:
    return {"keputusan": keputusan, "kategori_baru": kategori_baru}


def test_agreement_counts_and_matrix() -> None:
    rows = audit_rows([
        row(1, "Shortlist", 80.0, keputusan=decision("setuju")),
        row(2, "Tidak lolos", 40.0, keputusan=decision("tolak")),  # tolak = sama: setuju
        row(3, "Perlu ditinjau", 60.0, keputusan=decision("ubah_kategori", "Shortlist")),
        row(4, "Shortlist", 75.0, keputusan=decision("tolak")),  # diubah ke Tidak lolos
        row(5, "Perlu ditinjau", 55.0),  # belum diputuskan
    ])  # fmt: skip
    result = agreement(rows)
    assert (result["n"], result["setuju"], result["diubah"], result["belum_diputuskan"]) == (
        4, 2, 2, 1,
    )  # fmt: skip
    assert result["persen_setuju"] == 50.0 and result["persen_diubah"] == 50.0
    assert result["matriks"]["Perlu ditinjau"]["Shortlist"] == 1
    assert result["matriks"]["Shortlist"]["Tidak lolos"] == 1
    assert result["matriks"]["Shortlist"]["Shortlist"] == 1
    assert result["peringatan"] == SMALL_SAMPLE_WARNING
    assert agreement([])["persen_setuju"] == 0.0


def test_flag_distribution_counts_candidates_once_per_kind() -> None:
    zone = "skor di dekat ambang bawah (49,9; variasi terukur ±2,5)"
    quote = "kutipan kompetensi 'x' tidak ditemukan di CV, nilai menjadi 0"
    rows = audit_rows([
        row(1, "Perlu ditinjau", 49.9, tanda=[zone, quote, quote]),
        row(2, "Shortlist", 80.0, tanda=[quote]),
        row(3, "Shortlist", 85.0),
    ])  # fmt: skip
    counts = {t["jenis"]: (t["kandidat"], t["persen"]) for t in flag_distribution(rows)}
    assert counts == {"Skor dekat ambang kategori": (1, 33.3), "Kutipan tidak ditemukan": (2, 66.7)}


# ---------------------------------------------------------------- halaman


def test_audit_page_explains_missing_sensitive_attributes(app_client) -> None:
    client, _ = app_client
    page = client.get("/audit")
    assert page.status_code == 200
    assert SMALL_SAMPLE_WARNING in page.text
    assert "jenis kelamin" in page.text and "tanpa persetujuan" in page.text
    for text in ("Atribut yang sengaja tidak diaudit", "Per bahasa CV", "Per sumber",
                 "Per format", "Kesepakatan sistem vs HR",
                 "Sebaran hal yang perlu dikonfirmasi"):  # fmt: skip
        assert text in page.text
    for column in ("Usia", "Agama", "Jenis kelamin</th>"):
        assert column not in page.text
