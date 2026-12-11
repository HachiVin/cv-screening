"""Test gerbang, skor, kategori, tools, jurusan, dan tanda (PRD 5) dengan data buatan."""

from datetime import date

import pytest

from screening.experience import ExperienceMonths
from screening.schema import CvExtraction, load_criteria
from screening.scoring import (
    CAT_REVIEW,
    FAIL,
    PASS,
    REJECT,
    REVIEW,
    SHORTLIST,
    Gate,
    MajorFit,
    categorize,
    experience_gate,
    major_fit,
    major_gate,
    normalize_tools,
    score_candidate,
    tools_score,
    zone_flags,
)

CRITERIA = load_criteria("criteria/junior_architect.json")
TODAY = date(2026, 12, 10)
# Teks CV tersamar rekaan: AutoCAD dipakai di pengalaman kerja, Skechup hanya di keahlian.
CV_TEXT = (
    "[NAMA]\nPENGALAMAN KERJA\nDrafter di PT Rekaan\nMembuat gambar kerja dengan Autocad\n"
    "KEAHLIAN\nSkechup"
)


def months(relevan: int, sebagian: int = 0) -> ExperienceMonths:
    return ExperienceMonths(relevan=relevan, sebagian=sebagian, total=relevan + sebagian)


def edu(jurusan: str | None, status: str = "lulus") -> dict:
    return {
        "jenjang": "S1",
        "jurusan": jurusan,
        "institusi": None,
        "tahun_mulai": None,
        "tahun_selesai": None,
        "status": status,
        "kutipan": "kutipan",
    }


# ---------------------------------------------------------------- tools


def test_tool_normalization_and_dedup() -> None:
    raw = [
        "Skechup", "Sketch Up", "3D SketchUp", "AUTOCAD", "Autodesk AutoCAD",
        "Revit Architecture", "V-ray", "V-Ray Render", "Enscape 3D", "enscape", "Rhino",
    ]  # fmt: skip
    assert normalize_tools(raw, CRITERIA) == [
        "SketchUp", "AutoCAD", "Revit", "V-Ray", "Enscape", "Rhino",
    ]  # fmt: skip


def test_tools_score_weights_times_evidence_factor() -> None:
    # AutoCAD 30, SketchUp 30, Revit 40; pengalaman 100%, hanya skill 50%, tidak 0
    full = {"AutoCAD": "pengalaman", "SketchUp": "pengalaman", "Revit": "pengalaman"}
    assert tools_score(full, CRITERIA) == 100
    assert tools_score({"AutoCAD": "pengalaman", "SketchUp": "skill"}, CRITERIA) == 45
    assert tools_score({"AutoCAD": "skill", "SketchUp": "skill", "Revit": "skill"}, CRITERIA) == 50
    assert tools_score({"AutoCAD": "tidak"}, CRITERIA) == 0 and tools_score({}, CRITERIA) == 0


# ---------------------------------------------------------------- jurusan


@pytest.mark.parametrize(
    ("jurusan", "kelas", "skor"),
    [
        ("Arsitektur (Teknik)", "sesuai_penuh", 100),
        ("Architectural Engineering", "sesuai_penuh", 100),
        ("Desain Interior", "sesuai_penuh", 100),
        ("Teknik Sipil", "terkait", 60),
        ("Teknik Gambar Bangunan", "terkait", 60),
        ("Landscape Design", "terkait", 60),
        ("Desain Komunikasi Visual", "lainnya", 0),
        ("Akuntansi", "lainnya", 0),
    ],
)
def test_major_classification(jurusan: str, kelas: str, skor: float) -> None:
    fit = major_fit(CvExtraction.model_validate({"education": [edu(jurusan)]}).education, CRITERIA)
    assert (fit.kelas, fit.skor) == (kelas, skor)


def test_best_major_wins_and_status_ignored() -> None:
    data = CvExtraction.model_validate(
        {"education": [edu("Teknik Gambar Bangunan"), edu("Architecture", "masih_kuliah")]}
    )
    assert major_fit(data.education, CRITERIA).skor == 100


# ---------------------------------------------------------------- gerbang


@pytest.mark.parametrize(
    ("rel", "part", "status"),
    [(24, 0, PASS), (23, 1, REVIEW), (0, 24, REVIEW), (23, 0, FAIL), (10, 13, FAIL)],
)
def test_experience_gate(rel: int, part: int, status: str) -> None:
    assert experience_gate(months(rel, part), CRITERIA).status == status


def test_major_gate_with_compensation() -> None:
    other = MajorFit("lainnya", 0, "Akuntansi")
    assert major_gate(other, months(47), CRITERIA).status == FAIL
    assert major_gate(other, months(48), CRITERIA).status == REVIEW
    related = MajorFit("terkait", 60, "Teknik Sipil")
    assert major_gate(related, months(0), CRITERIA).status == PASS
    assert major_gate(MajorFit(None, 0, None), months(0), CRITERIA).status == REVIEW


# ---------------------------------------------------------------- kategori


def gates(*statuses: str) -> dict[str, Gate]:
    return {f"g{i}": Gate(s, "") for i, s in enumerate(statuses)}


LOW = "skor di dekat ambang bawah"
HIGH = "skor di dekat ambang Shortlist"
NEAR = "hampir Shortlist"


@pytest.mark.parametrize(
    ("statuses", "total", "category", "flag"),
    [
        # zona ambang bawah (PRD 5.3): 47,5 sampai < 50 tanpa Gugur -> Perlu ditinjau
        ((PASS, PASS), 47.4, REJECT, None),
        ((PASS, PASS), 47.5, CAT_REVIEW, LOW),
        ((PASS, PASS), 49.9, CAT_REVIEW, LOW),
        ((PASS, REVIEW), 49.9, CAT_REVIEW, LOW),
        ((PASS, PASS), 50.0, CAT_REVIEW, None),
        # hampir Shortlist: 67,5 sampai < 70, tetap Perlu ditinjau
        ((PASS, PASS), 67.4, CAT_REVIEW, None),
        ((PASS, PASS), 67.5, CAT_REVIEW, NEAR),
        ((PASS, PASS), 69.9, CAT_REVIEW, NEAR),
        ((PASS, REVIEW), 68.0, CAT_REVIEW, None),  # gerbang belum Lolos: bukan hampir Shortlist
        # zona ambang Shortlist: 70 sampai 72,5, tetap Shortlist
        ((PASS, PASS), 70.0, SHORTLIST, HIGH),
        ((PASS, PASS), 72.5, SHORTLIST, HIGH),
        ((PASS, PASS), 72.6, SHORTLIST, None),
        ((PASS, REVIEW), 71.0, CAT_REVIEW, None),
        ((PASS, REVIEW), 95.0, CAT_REVIEW, None),
        # gerbang Gugur: tetap Tidak lolos, di zona mana pun, tanpa tanda zona
        ((PASS, FAIL), 47.5, REJECT, None),
        ((FAIL, PASS), 49.9, REJECT, None),
        ((PASS, FAIL), 68.0, REJECT, None),
        ((PASS, FAIL), 71.0, REJECT, None),
        ((PASS, FAIL), 95.0, REJECT, None),
    ],
)
def test_category_and_threshold_zone(
    statuses: tuple[str, ...], total: float, category: str, flag: str | None
) -> None:
    g = gates(*statuses)
    assert categorize(g, total, CRITERIA) == category
    flags = zone_flags(g, total, category, CRITERIA)
    assert [f.split(" (")[0] for f in flags] == ([flag] if flag else [])


def test_zone_flag_text_and_zone_off() -> None:
    [flag] = zone_flags(gates(PASS, PASS), 49.9, CAT_REVIEW, CRITERIA)
    assert flag == "skor di dekat ambang bawah (49,9; variasi terukur ±2,5)"
    off = CRITERIA.model_copy(update={"zona_ambang": 0.0})
    assert categorize(gates(PASS, PASS), 49.9, off) == REJECT
    assert zone_flags(gates(PASS, PASS), 70.0, SHORTLIST, off) == []


def test_zone_width_not_in_assessment_cache_key() -> None:
    from screening.assess import input_hash

    wider = CRITERIA.model_copy(update={"zona_ambang": 5.0})
    assert input_hash({}, CRITERIA, "teks") == input_hash({}, wider, "teks")


# ---------------------------------------------------------------- gabungan dan tanda


def candidate(**overrides) -> CvExtraction:
    base = {
        "education": [edu("Arsitektur", "perkiraan_lulus")],
        "experiences": [
            {
                "jabatan": "Junior Architect",
                "perusahaan": None,
                "jenis": "freelance",
                "mulai": "2021-03",
                "selesai": "2021-09",
                "deskripsi": "Renovasi rumah (2022). Desain salon (2021).",
                "kutipan": "Junior Architect",
            },
            {
                "jabatan": "Site Architect",
                "perusahaan": "PT Bangun",
                "jenis": "penuh_waktu",
                "mulai": "2022-01",
                "selesai": "present",
                "deskripsi": "Supervisi pembangunan.",
                "kutipan": "Site Architect",
            },
        ],
        "tools": ["Autocad", "Skechup"],
        "klaim_lama_pengalaman": {"tahun": 10, "kutipan": "10 years"},
    }
    return CvExtraction.model_validate({**base, **overrides})


def test_score_candidate_components_and_flags() -> None:
    comp = {"gambar_teknis": 2, "pemodelan_visualisasi": 1}
    result = score_candidate(candidate(), ["sebagian", "relevan"], comp, CRITERIA, TODAY, CV_TEXT)
    assert (result.months.relevan, result.months.sebagian) == (60, 7)
    assert result.components["pengalaman"] == 100
    assert result.components["kompetensi"] == 30
    assert result.tool_evidence == {"AutoCAD": "pengalaman", "SketchUp": "skill", "Revit": "tidak"}
    assert result.components["tools"] == 45  # 30 + 30 x 50%
    # 45 + 0.25*30 + 0.20*45 + 10 = 71.5
    assert result.total == 71.5
    assert result.category == SHORTLIST
    joined = " | ".join(result.flags)
    assert "perkiraan lulus" in joined
    assert "di luar periode kerja" in joined and "2022" in joined
    assert "klaim 10 tahun" in joined  # 120 vs 67 bulan
    assert "Available join ASAP" in joined
    assert "overqualified" not in joined  # 60 bulan bukan > 60


def test_overqualified_flag() -> None:
    result = score_candidate(candidate(), ["relevan", "relevan"], {}, CRITERIA, TODAY, CV_TEXT)
    assert any("overqualified" in f for f in result.flags)  # 67 bulan relevan


# ---------------------------------------------------------------- gerbang di ambang batas


def borderline_like(drafter_months: tuple[str, str] = ("2021-11", "present")) -> CvExtraction:
    """Kasus ambang batas: drafter 'tidak' panjang + 7 bulan relevan -> gerbang Gugur."""
    return candidate(
        experiences=[
            {
                "jabatan": "Drafter Testing", "perusahaan": "PT Struktur", "jenis": "penuh_waktu",
                "mulai": drafter_months[0], "selesai": drafter_months[1], "deskripsi": "Gambar.",
                "kutipan": "Drafter Testing",
            },
            {
                "jabatan": "Junior Architect", "perusahaan": None, "jenis": "freelance",
                "mulai": "2021-03", "selesai": "2021-09", "deskripsi": "Renovasi rumah.",
                "kutipan": "Junior Architect",
            },
        ],
        klaim_lama_pengalaman=None,
    )  # fmt: skip


def borderline(flags: list[str]) -> list[str]:
    return [f for f in flags if f.startswith("gerbang di ambang batas")]


def test_borderline_flag_for_borderline_case_keeps_category() -> None:
    result = score_candidate(borderline_like(), ["tidak", "relevan"], {}, CRITERIA, TODAY, CV_TEXT)
    assert result.gates["pengalaman"].status == FAIL
    assert result.category == REJECT
    [flag] = borderline(result.flags)
    assert "#0 Drafter Testing" in flag and "Perlu ditinjau" in flag


def test_no_borderline_flag_when_relabel_is_not_enough() -> None:
    # drafter hanya 6 bulan: 6 + 7 = 13 < 24, tetap Gugur
    result = score_candidate(
        borderline_like(("2023-01", "2023-06")), ["tidak", "relevan"], {}, CRITERIA, TODAY, CV_TEXT
    )
    assert result.gates["pengalaman"].status == FAIL
    assert borderline(result.flags) == []


def test_no_borderline_flag_when_gate_not_failed() -> None:
    result = score_candidate(
        borderline_like(), ["sebagian", "relevan"], {}, CRITERIA, TODAY, CV_TEXT
    )
    assert result.gates["pengalaman"].status == REVIEW
    assert borderline(result.flags) == []


@pytest.mark.parametrize(
    ("major", "expected"),
    [("Arsitektur (Teknik)", "Arsitektur, Teknik"), ("Architecture", "Architecture"),
     ("Teknik Sipil (S1) (Struktur)", "Teknik Sipil, S1, Struktur"), (None, None)],
)  # fmt: skip
def test_inline_parens(major: str | None, expected: str | None) -> None:
    from screening.scoring import inline_parens

    assert inline_parens(major) == expected


def test_no_double_parentheses_in_education_flag_and_major_gate() -> None:
    """'(Arsitektur (Teknik))' menjadi '(Arsitektur, Teknik)' di tanda dan alasan."""
    extraction = candidate(education=[edu("Arsitektur (Teknik)", "perkiraan_lulus")])
    result = score_candidate(extraction, ["sebagian", "relevan"], {}, CRITERIA, TODAY, CV_TEXT)
    assert "status pendidikan: perkiraan lulus (Arsitektur, Teknik)" in result.flags
    assert "gerbang jurusan: Lolos (jurusan sesuai: Arsitektur, Teknik)" in result.reasons
    assert not any("))" in text for text in [*result.flags, *result.reasons])
    assert result.major.jurusan == "Arsitektur (Teknik)"  # data asli tidak diubah


@pytest.mark.parametrize(("year", "expected"), [
    (2025, "perkiraan lulus sudah lewat: 2025 (Arsitektur)"),  # tahun lalu: sudah lewat
    (2026, "status pendidikan: perkiraan lulus (Arsitektur)"),  # tahun proses: belum lewat
    (None, "status pendidikan: perkiraan lulus (Arsitektur)"),  # tahun tidak tertulis
])  # fmt: skip
def test_graduation_passed_replaces_education_flag_without_changing_score(year, expected) -> None:
    base = score_candidate(candidate(education=[edu("Arsitektur", "lulus")]),
                           ["sebagian", "relevan"], {}, CRITERIA, TODAY, CV_TEXT)  # fmt: skip
    expected_edu = {**edu("Arsitektur", "perkiraan_lulus"), "tahun_selesai": year}
    result = score_candidate(candidate(education=[expected_edu]), ["sebagian", "relevan"], {},
                             CRITERIA, TODAY, CV_TEXT)  # fmt: skip
    education = [f for f in result.flags if "pendidikan" in f or "lulus" in f]
    assert education == [expected]  # satu tanda, tidak dua untuk hal yang sama
    assert (result.total, result.category) == (base.total, base.category)
