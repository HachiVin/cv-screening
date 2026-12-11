"""Test pertanyaan wawancara (template per jenis tanda) dan tanda design & build.

Semua data rekaan. Satu test per template.
"""

from __future__ import annotations

import pytest

from screening.experience import ExperienceMonths
from screening.interview import JobRef, jobs_from_stored, suggest_questions, top_questions
from screening.notify import render_markdown, success_notice
from screening.scoring import FAIL, PASS, REVIEW, Gate, design_build_flags

JOBS = [
    JobRef("Site Architect", "PT Bangun Rekaan", "2023-01", "present", "sebagian"),
    JobRef("Drafter", "CV Garis Rekaan", "2021", "2022", "tidak"),
    JobRef("Junior Designer", "Studio Rekaan", "2019-02", "2020-12", "relevan"),
]
NAMES = {"gambar_teknis": "Gambar teknis"}


def ask(flag: str, jobs: list[JobRef] = JOBS) -> list[str]:
    return [q.teks for q in suggest_questions([flag], jobs, NAMES)]


# ---------------------------------------------------------------- tanda design & build


def test_design_build_flag_only_when_gate_needs_review() -> None:
    months = ExperienceMonths(relevan=12, sebagian=18, total=30)
    [flag] = design_build_flags(Gate(REVIEW, "x"), months)
    assert flag == (
        "Pengalaman design & build belum terbukti di CV (relevan 12 bulan, "
        "relevan + sebagian 30 bulan)"
    )
    assert design_build_flags(Gate(PASS, "x"), months) == []
    assert design_build_flags(Gate(FAIL, "x"), months) == []


# ---------------------------------------------------------------- satu test per template


def test_template_design_build_names_each_partial_job() -> None:
    flag = "Pengalaman design & build belum terbukti di CV (relevan 12 bulan, relevan + sebagian 30 bulan)"  # noqa: E501
    assert ask(flag) == [
        "Di posisi Site Architect di PT Bangun Rekaan, apakah Anda terlibat sampai tahap "
        "konstruksi/pengawasan? Ceritakan satu proyeknya."
    ]


def test_template_claim_mismatch() -> None:
    flag = "klaim 5 tahun pengalaman tidak sesuai riwayat kerja (30 bulan, selisih 30 bulan)"
    [question] = ask(flag)
    assert "pengalaman 5 tahun" in question and "30 bulan" in question
    assert "posisi, perusahaan, periode" in question


def test_template_project_date_outside_period() -> None:
    flag = (
        "tanggal proyek di luar periode kerja: pekerjaan #0 (Site Architect, 2023-01 s.d. "
        "present) menyebut tahun 2018, 2019"
    )
    assert ask(flag) == [
        "Di posisi Site Architect di PT Bangun Rekaan (2023-01 s.d. sekarang), CV menyebut "
        "proyek tahun 2018, 2019. Proyek itu dikerjakan kapan, di perusahaan mana, dan apa "
        "peran Anda?"
    ]


def test_template_education_status() -> None:
    [question] = ask("status pendidikan: masih kuliah (Arsitektur, Teknik)")
    assert question.startswith("Pendidikan Arsitektur, Teknik tertulis masih kuliah.")
    assert "perkiraan lulus" in question


def test_template_borderline_gate_names_the_job() -> None:
    flag = (
        "gerbang di ambang batas: gerbang pengalaman menjadi Perlu ditinjau bila pekerjaan "
        "#1 Drafter dinilai sebagian (relevan + sebagian 24 bulan); periksa label pekerjaan ini"
    )
    assert ask(flag) == [
        "Di posisi Drafter di CV Garis Rekaan, apa saja pekerjaan desain atau pembangunan yang "
        "Anda tangani? Sebutkan satu proyek dan peran Anda."
    ]


def test_template_quote_not_found_competency_and_job() -> None:
    competency = ask("kutipan kompetensi 'gambar_teknis' tidak ditemukan di CV, nilai menjadi 0")
    assert competency == [
        "Ceritakan contoh nyata gambar teknis yang pernah Anda kerjakan: di posisi dan "
        "perusahaan mana, dan apa hasilnya?"
    ]
    job = ask("kutipan label pekerjaan #2 tidak ditemukan di CV")
    assert job == [
        "Di posisi Junior Designer di Studio Rekaan, apa tugas utama Anda? Ceritakan satu "
        "proyek yang Anda tangani."
    ]


def test_template_year_only_period() -> None:
    assert ask("#1 Drafter: hanya tahun yang tertulis, 12 bulan tidak pasti") == [
        "Untuk posisi Drafter di CV Garis Rekaan (2021 s.d. 2022), CV hanya mencantumkan "
        "tahun. Bulan berapa Anda mulai dan selesai?"
    ]


def test_template_availability_mentions_current_employer() -> None:
    flag = "Ketersediaan bergabung segera (Available join ASAP): konfirmasi saat wawancara"
    assert ask(flag) == [
        "Kapan Anda bisa mulai bergabung, dan berapa lama masa pemberitahuan di posisi "
        "Site Architect di PT Bangun Rekaan yang harus dijalani?"
    ]
    assert "masa pemberitahuan yang harus" in ask(flag, JOBS[1:])[0]  # tidak sedang bekerja


@pytest.mark.parametrize(
    "flag",
    [
        "skor di dekat ambang bawah (49,9; variasi terukur ±2,5)",
        "skor di dekat ambang Shortlist (71; variasi terukur ±2,5)",
        "hampir Shortlist (68; variasi terukur ±2,5)",
    ],
)
def test_template_threshold_zone_asks_for_weakest_competencies(flag: str) -> None:
    names = {"gambar_teknis": "Gambar teknis", "supplier_material": "Kerja dengan supplier",
             "building_code": "Building code"}  # fmt: skip
    values = {"gambar_teknis": 2, "supplier_material": 1, "building_code": 0}
    [q] = suggest_questions([flag], JOBS, names, values)
    assert q.jenis == "zona_skor"
    assert q.teks.startswith("Ceritakan contoh nyata building code dan kerja dengan supplier ")
    assert "gambar teknis" not in q.teks  # sudah bernilai maksimal
    [fallback] = suggest_questions([flag], JOBS, names, {"gambar_teknis": 2})
    assert fallback.teks.startswith("Ceritakan satu proyek yang paling mewakili")


# ---------------------------------------------------------------- urutan dan notifikasi


def test_order_dedupe_and_top_three_without_routine() -> None:
    flags = [
        "Ketersediaan bergabung segera (Available join ASAP): konfirmasi saat wawancara",
        "konfirmasi soft skill saat wawancara: creative",  # tanpa template
        "#1 Drafter: hanya tahun yang tertulis, 12 bulan tidak pasti",
        "status pendidikan: masih kuliah (Arsitektur)",
        "klaim 5 tahun pengalaman tidak sesuai riwayat kerja (30 bulan, selisih 30 bulan)",
        "klaim 5 tahun pengalaman tidak sesuai riwayat kerja (30 bulan, selisih 30 bulan)",
        "Pengalaman design & build belum terbukti di CV (relevan 12 bulan, relevan + sebagian 30 bulan)",  # noqa: E501
    ]
    questions = suggest_questions(flags, JOBS, NAMES)
    assert [q.jenis for q in questions] == [
        "design_build", "klaim", "pendidikan", "periode_tahun", "ketersediaan",
    ]  # fmt: skip
    top = top_questions(questions)
    assert len(top) == 3 and top == [q.teks for q in questions[:3]]
    assert top_questions(questions[-1:]) == []  # konfirmasi rutin tidak ikut notifikasi


def test_top_three_takes_one_per_kind_first() -> None:
    flags = [
        "Pengalaman design & build belum terbukti di CV (relevan 0 bulan, relevan + sebagian 40 bulan)",  # noqa: E501
        "status pendidikan: masih kuliah (Arsitektur)",
    ]
    jobs = [JobRef(f"Drafter {i}", f"PT Rekaan {i}", "2022-01", "2022-12", "sebagian")
            for i in range(3)]  # fmt: skip
    questions = suggest_questions(flags, jobs)
    assert [q.jenis for q in questions] == ["design_build"] * 3 + ["pendidikan"]
    top = top_questions(questions)
    assert "Drafter 0" in top[0] and top[1].startswith("Pendidikan Arsitektur")
    assert "Drafter 1" in top[2] and len(top) == 3


def test_dingtalk_message_lists_at_most_three_questions() -> None:
    questions = [f"Pertanyaan {i}?" for i in range(1, 6)]
    notice = success_notice(7, "Rina", "Junior Architect", 64.0, REVIEW,
                            ["status pendidikan: masih kuliah (Arsitektur)"], ["x"],
                            questions)  # fmt: skip
    text = render_markdown(notice, "http://dashboard.test")["markdown"]["text"]
    assert "Pertanyaan wawancara yang disarankan" in text
    assert "1. Pertanyaan 1?" in text and "3. Pertanyaan 3?" in text
    assert "Pertanyaan 4?" not in text
    empty = success_notice(7, "Rina", "Junior Architect", 64.0, REVIEW, ["x"], ["x"])
    text = render_markdown(empty, "http://dashboard.test")["markdown"]["text"]
    assert "Pertanyaan wawancara" not in text


def test_jobs_from_stored_rows() -> None:
    ekstraksi = {"data": {"experiences": [
        {"jabatan": "Drafter", "perusahaan": None, "mulai": "2021", "selesai": "2022"},
    ]}}  # fmt: skip
    penilaian = {"label": [{"index": 0, "label": "tidak"}]}
    [job] = jobs_from_stored(ekstraksi, penilaian)
    assert job == JobRef("Drafter", None, "2021", "2022", "tidak")
    assert job.place == "posisi Drafter"
    assert jobs_from_stored(None, None) == []
