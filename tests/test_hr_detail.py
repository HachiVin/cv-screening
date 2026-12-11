"""Ringkasan cepat, alasan kategori, dan penggabungan pertanyaan (template, tanpa LLM).
Semua nama jabatan dan perusahaan di sini rekaan."""

from __future__ import annotations

import json
from pathlib import Path

from app import hr_detail
from screening.schema import Criteria

CRITERIA_FILE = Path(__file__).parents[1] / "criteria" / "junior_architect.json"
CRITERIA = Criteria.model_validate(json.loads(CRITERIA_FILE.read_text("utf-8")))
JOBS = [("interior designer", "Studio Rekaan Satu", "sebagian"),
        ("ARCHITECTURAL DRAFTER", "Biro Rekaan Dua", "sebagian"),
        ("site engineer", "Kontraktor Rekaan Tiga", "relevan"),
        ("Drafter teknik", "Pabrik Rekaan Empat", "tidak")]  # fmt: skip
ROUTINE = ["Ketersediaan bergabung segera (Available join ASAP): konfirmasi saat wawancara",
           "konfirmasi soft skill saat wawancara: kreatif, teliti"]  # fmt: skip


def make_detail(category: str, gates: dict, flags: list[str], total: float = 80.0) -> dict:
    return {
        "kriteria": CRITERIA,
        "ekstraksi": {"data": {"experiences": [
            {"jabatan": j, "perusahaan": p, "mulai": "2020-01", "selesai": "2021-01"}
            for j, p, _ in JOBS]}},
        "penilaian": {"label": [{"index": i, "label": lab} for i, (_, _, lab) in enumerate(JOBS)],
                      "kompetensi": [{"id": "gambar_teknis", "nilai": 2},
                                     {"id": "pemodelan_visualisasi", "nilai": 2},
                                     {"id": "supplier_material", "nilai": 0}]},
        "skor": {"total": total, "kategori": category, "gerbang": gates, "tanda": flags + ROUTINE,
                 "bulan": {"relevan": 14, "sebagian": 93, "total": 107},
                 "komponen": {"pengalaman": 100, "kompetensi": 60, "tools": 50, "pendidikan": 100},
                 "bukti_tools": {"AutoCAD": "pengalaman", "SketchUp": "skill", "Revit": "tidak"}},
    }  # fmt: skip


MAJOR_OK = {"status": "Lolos", "alasan": "jurusan sesuai: Arsitektur, Teknik"}
EXP_REVIEW = {"status": "Perlu ditinjau", "alasan": "relevan 14 bulan, relevan + sebagian 107"}
REVIEW_FLAGS = [
    "Pengalaman design & build belum terbukti di CV (relevan 14 bulan, relevan + sebagian 107)",
    "pekerjaan #0 (interior designer): relevansi dari jabatan saja",
    "pekerjaan #1 (ARCHITECTURAL DRAFTER): relevansi dari jabatan saja",
]


def review_extras() -> dict:
    gates = {"jurusan": MAJOR_OK, "pengalaman": EXP_REVIEW}
    return hr_detail.detail_extras(make_detail("Perlu ditinjau", gates, REVIEW_FLAGS))


def test_same_issue_for_several_jobs_is_one_card_with_one_question() -> None:
    cards = review_extras()["konfirmasi"]
    assert [c["jenis"] for c in cards] == ["design_build", "jabatan_saja"]
    title_only = cards[1]
    assert title_only["pertanyaan"].count("?") == 1
    assert ("Interior Designer (Studio Rekaan Satu) dan Architectural Drafter (Biro Rekaan Dua)"
            in title_only["pertanyaan"])  # fmt: skip
    design = cards[0]["pertanyaan"]  # semua pekerjaan "desain saja" dalam satu pertanyaan
    assert "Interior Designer" in design and "Architectural Drafter" in design
    assert design.count("?") == 1 and "Site Engineer" not in design


def test_routine_confirmations_are_one_small_line() -> None:
    extras = review_extras()
    assert all("bergabung" not in c["teks"] for c in extras["konfirmasi"])
    assert extras["rutin"] == ("Rutin untuk semua kandidat: tanyakan kapan bisa mulai bergabung "
                               "dan soft skill (kreatif, teliti).")  # fmt: skip


def test_category_reason_is_plain_sentence() -> None:
    reason = review_extras()["alasan_hr"]
    assert reason.startswith(
        "Jurusan sesuai (Arsitektur, Teknik). Pengalaman desain & konstruksi yang tertulis 14 "
        "bulan dari syarat 24 bulan, tetapi total pengalaman arsitektur 107 bulan, sehingga "
        "perlu ditinjau HR.")  # fmt: skip
    assert "Skor 80,0" in reason
    for technical in ("gerbang", "relevan ", "sebagian", "PRD", "kehilangan"):
        assert technical not in reason


def test_quick_summary_from_template_max_three_lines() -> None:
    summary = review_extras()["ringkasan"]
    assert summary["kekuatan"] == [
        "Kompetensi kuat: Gambar teknis dan Pemodelan/visualisasi.",
        "Memakai AutoCAD di pekerjaan.", "Jurusan sesuai (Arsitektur, Teknik).",
    ]  # fmt: skip
    assert summary["konfirmasi"] == ["Pengalaman konstruksi belum tertulis",
                                     "Relevansi hanya dari nama jabatan"]  # fmt: skip
    assert summary["tindakan"] == [  # skor 80 >= 70 tetapi Perlu ditinjau
        "Kandidat kuat. Jadwalkan telepon singkat (15 menit) untuk mengonfirmasi pengalaman "
        "konstruksi."
    ]
    assert all(len(lines) <= 3 for lines in summary.values())


def test_actions_per_category() -> None:
    exp_fail = {"status": "Gugur", "alasan": "relevan 14 + sebagian 0 bulan, di bawah ambang"}
    borderline = ("gerbang di ambang batas: gerbang pengalaman menjadi Perlu ditinjau bila "
                  "pekerjaan #3 Drafter teknik dinilai sebagian (relevan + sebagian 30 bulan); "
                  "periksa label pekerjaan ini")  # fmt: skip
    rejected = hr_detail.detail_extras(
        make_detail(
            "Tidak lolos", {"jurusan": MAJOR_OK, "pengalaman": exp_fail}, [borderline], 40.1
        )
    )
    assert rejected["ringkasan"]["tindakan"][0] == (
        "Cek ulang label pekerjaan Drafter Teknik: bisa mengubah syarat pengalaman."
    )
    assert "Drafter Teknik (Pabrik Rekaan Empat)" in rejected["konfirmasi"][0]["pertanyaan"]
    exp_ok = {"status": "Lolos", "alasan": "relevan 30 bulan >= 24"}
    shortlist = hr_detail.detail_extras(
        make_detail("Shortlist", {"jurusan": MAJOR_OK, "pengalaman": exp_ok}, [], 85.0)
    )
    assert shortlist["ringkasan"]["tindakan"] == ["Jadwalkan wawancara."]
    assert shortlist["ringkasan"]["konfirmasi"] == [] and shortlist["konfirmasi"] == []


def test_gate_rows_use_hr_terms() -> None:
    rows = review_extras()["syarat"]
    assert [(r["nama"], r["status"]) for r in rows] == [
        ("Jurusan", "Terpenuhi"),
        ("Pengalaman desain & konstruksi", "Perlu ditinjau"),
    ]


def test_questions_do_not_repeat_explanation_and_use_hr_format() -> None:
    flags = ["pekerjaan #1 (ARCHITECTURAL DRAFTER): relevansi dari jabatan saja",
             "tanggal proyek di luar periode kerja: pekerjaan #1 (ARCHITECTURAL DRAFTER, "
             "2020-01 s.d. 2021-01) menyebut tahun 2018, 2019",
             "klaim 5 tahun pengalaman tidak sesuai riwayat kerja (48 bulan, selisih 12 bulan)",
             "status pendidikan: masih kuliah (Arsitektur Rekaan)"]  # fmt: skip
    gates = {"jurusan": MAJOR_OK, "pengalaman": EXP_REVIEW}
    cards = hr_detail.detail_extras(make_detail("Perlu ditinjau", gates, flags))["konfirmasi"]
    for card in cards:
        first_sentence = card["teks"].split(".")[0]
        assert first_sentence not in card["pertanyaan"], card["jenis"]
    project = next(c for c in cards if c["jenis"] == "tanggal_proyek")
    assert "Architectural Drafter (Jan 2020 – Jan 2021)" in project["teks"]
    assert "2018 dan 2019" in project["teks"] and "ARCHITECTURAL" not in project["pertanyaan"]
    assert "s.d." not in project["teks"] + project["pertanyaan"]


def test_firmer_actions_by_score_and_category() -> None:
    gates = {"jurusan": MAJOR_OK, "pengalaman": EXP_REVIEW}
    weaker = hr_detail.detail_extras(make_detail("Perlu ditinjau", gates, REVIEW_FLAGS, 64.0))
    assert weaker["ringkasan"]["tindakan"] == [  # dua kalimat "Tinjau" digabung
        "Tinjau pengalaman konstruksi dan hal lain yang perlu dikonfirmasi sebelum "
        "menghubungi kandidat."]  # fmt: skip
    edge = hr_detail.detail_extras(make_detail("Perlu ditinjau", gates, REVIEW_FLAGS, 70.0))
    assert edge["ringkasan"]["tindakan"][0].startswith("Kandidat kuat.")
    exp_fail = {"status": "Gugur", "alasan": "relevan 3 + sebagian 0 bulan, di bawah ambang"}
    plain = hr_detail.detail_extras(
        make_detail("Tidak lolos", {"jurusan": MAJOR_OK, "pengalaman": exp_fail}, [], 30.0)
    )
    assert plain["ringkasan"]["tindakan"] == ["Tidak perlu tindakan lanjutan."]


def test_profile_line_total_years_last_position_highest_education() -> None:
    detail = make_detail("Perlu ditinjau", {"jurusan": MAJOR_OK, "pengalaman": EXP_REVIEW},
                         REVIEW_FLAGS)  # fmt: skip
    detail["ekstraksi"]["data"]["experiences"][1].update(mulai="2021-03", selesai="present")
    detail["ekstraksi"]["data"]["education"] = [
        {"jenjang": "SMK", "jurusan": "Gambar Bangunan", "status": "lulus"},
        {"jenjang": "S1", "jurusan": "Arsitektur", "status": "masih_kuliah"},
    ]
    assert hr_detail.detail_extras(detail)["profil"] == (
        "Pengalaman kerja 8,9 tahun (relevan arsitektur 8,9 tahun) · Posisi terakhir: "
        "Architectural Drafter (Mar 2021 – sekarang)"
        " · Pendidikan: S1 Arsitektur (masih kuliah)"
    )
    detail["ekstraksi"]["data"]["education"] = []
    detail["skor"]["bulan"]["total"] = 24
    assert hr_detail.detail_extras(detail)["profil"].startswith(
        "Pengalaman kerja 2,0 tahun (relevan arsitektur 8,9 tahun) · Posisi"
    )


def test_graduation_passed_card_and_question() -> None:
    gates = {"jurusan": MAJOR_OK, "pengalaman": EXP_REVIEW}
    flags = ["perkiraan lulus sudah lewat: 2023 (Arsitektur Rekaan)"]
    extras = hr_detail.detail_extras(make_detail("Perlu ditinjau", gates, flags, 64.0))
    [card] = extras["konfirmasi"]
    assert card["judul"] == "Perkiraan lulus sudah lewat"
    assert card["teks"] == ("Pendidikan Arsitektur Rekaan tertulis perkiraan lulus 2023; tahun "
                            "itu sudah lewat.")  # fmt: skip
    assert card["pertanyaan"] == ("Apakah Anda sudah lulus? Mohon lampirkan ijazah atau surat "
                                  "keterangan lulus.")  # fmt: skip
    assert extras["ringkasan"]["konfirmasi"] == ["Perkiraan lulus sudah lewat"]


def test_profile_education_has_no_double_parentheses() -> None:
    education = [{"jenjang": "S1", "jurusan": "Arsitektur (Teknik)", "status": "perkiraan_lulus"}]
    assert hr_detail.highest_education(education) == "S1 Arsitektur, Teknik (perkiraan lulus)"


def test_category_reason_matches_real_cause_and_criteria_thresholds() -> None:
    gates = {"jurusan": MAJOR_OK, "pengalaman": EXP_REVIEW}
    high = hr_detail.detail_extras(make_detail("Perlu ditinjau", gates, REVIEW_FLAGS, 80.0))
    assert ("Skor 80,0 sudah di atas batas Shortlist (70), tetapi satu syarat wajib perlu "
            "ditinjau HR.") in high["alasan_hr"]  # fmt: skip
    assert "di antara batas" not in high["alasan_hr"]
    middle = hr_detail.detail_extras(make_detail("Perlu ditinjau", gates, REVIEW_FLAGS, 64.0))
    assert "Skor 64,0 di antara batas Tidak lolos (47,5) dan Shortlist (70)." in (
        middle["alasan_hr"])  # fmt: skip
    near = hr_detail.detail_extras(make_detail("Perlu ditinjau", gates, REVIEW_FLAGS, 49.9))
    assert "Skor 49,9 mendekati batas Tidak lolos (47,5)" in near["alasan_hr"]
    exp_ok = {"status": "Lolos", "alasan": "relevan 30 bulan >= 24"}
    passed = {"jurusan": MAJOR_OK, "pengalaman": exp_ok}
    low = hr_detail.detail_extras(make_detail("Tidak lolos", passed, [], 40.0))
    assert "Skor 40,0 di bawah batas Tidak lolos (47,5)." in low["alasan_hr"]
    for extras in (high, middle, near, low):  # batas 50 tidak pernah disebut
        assert "(50)" not in extras["alasan_hr"] and " 50," not in extras["alasan_hr"]


def test_profile_uses_same_months_as_category_reason() -> None:
    detail = make_detail("Perlu ditinjau", {"jurusan": MAJOR_OK, "pengalaman": EXP_REVIEW},
                         REVIEW_FLAGS)  # fmt: skip
    detail["skor"]["bulan"].update(relevan=7, sebagian=0, total=69)
    extras = hr_detail.detail_extras(detail)
    assert extras["profil"].startswith("Pengalaman kerja 5,8 tahun (relevan arsitektur 0,6 tahun)")
    assert "total pengalaman arsitektur 7 bulan" in extras["alasan_hr"]  # 7/12 = 0,6


def test_shortlist_with_graduation_passed_asks_for_diploma() -> None:
    exp_ok = {"status": "Lolos", "alasan": "relevan 30 bulan >= 24"}
    flags = ["perkiraan lulus sudah lewat: 2025 (Arsitektur)",
             "kemungkinan overqualified: relevan 70 bulan"]  # fmt: skip
    extras = hr_detail.detail_extras(
        make_detail("Shortlist", {"jurusan": MAJOR_OK, "pengalaman": exp_ok}, flags, 85.0)
    )
    assert extras["ringkasan"]["tindakan"] == [
        "Jadwalkan wawancara dan minta ijazah atau surat keterangan lulus.",
        "Saat wawancara, konfirmasi minat pada posisi junior.",
    ]
    for lines in (extras["ringkasan"]["tindakan"],):
        assert not any("belum tertulis" in line for line in lines)


BORDER = "gerbang di ambang batas: gerbang pengalaman menjadi Perlu ditinjau bila ..."
EXP_OK = {"status": "Lolos", "alasan": "relevan 30 bulan"}
EXP_FAIL = {"status": "Gugur", "alasan": "relevan 7 bulan, relevan + sebagian 20"}
NOTICE_CASES = [
    ("Shortlist", EXP_OK, [], 82.0, "Shortlist · Rina Rekaan", "(batas Shortlist 70)"),
    ("Perlu ditinjau", EXP_REVIEW, REVIEW_FLAGS, 64.0, "Perlu ditinjau · Rina Rekaan",
     "kurang (14 dari 24 bulan)"),
    ("Tidak lolos", EXP_FAIL, [BORDER], 43.6, "Tidak lolos, perlu dicek · Rina Rekaan",
     "di bawah syarat 24 bulan"),
]  # fmt: skip


def notice_detail(category: str, exp: dict, flags: list[str], total: float) -> dict:
    detail = make_detail(category, {"jurusan": MAJOR_OK, "pengalaman": exp}, flags, total)
    detail["kandidat"] = {"id": 3}
    detail["pribadi"] = {"nama": ["Rina Rekaan"], "nama_file": "CV Sample 3.pdf"}
    return detail


def test_notification_per_category_uses_dashboard_data() -> None:
    from app.worker import stored_notice
    from screening.notify import render_action_card

    for category, exp, flags, total, title, _ in NOTICE_CASES:
        detail = notice_detail(category, exp, flags, total)
        page = hr_detail.detail_extras(detail)
        f = hr_detail.Facts(detail, CRITERIA)
        card = render_action_card(stored_notice(detail, demo=False), "http://d")["actionCard"]
        head, items = card["text"].split("\n\n")
        assert card["title"] == title.replace(" · ", ": ") and head == f"**{card['title']}**"
        assert f"- **Skor:** {hr_detail.fmt_score(total)}" in items
        assert f"- **Alasan utama:** {hr_detail.short_reason(f)}" in items
        for card_ in page["konfirmasi"][:3]:
            assert f"  - {card_['judul']}" in items
            if card_.get("pertanyaan"):
                assert card_["pertanyaan"] in items  # teks sama dengan dashboard
        assert items.endswith(f"- **Saran:** {' '.join(page['ringkasan']['tindakan'])}")
        assert card["singleURL"] == "http://d/kandidat/3"
        for term in ("gerbang", "relevan", "sebagian", "ambang", "komponen", "poin", "#",
                     "s.d.", "@"):  # fmt: skip
            assert term not in card["text"].replace("**", ""), (category, term)


def _numbers(text: str) -> set[str]:
    import re

    return set(re.findall(r"\d+(?:,\d+)?", text))


def test_short_reason_facts_match_dashboard_reason() -> None:
    for category, exp, flags, total, _, phrase_end in NOTICE_CASES:
        detail = notice_detail(category, exp, flags, total)
        f = hr_detail.Facts(detail, detail["kriteria"])
        phrase = hr_detail.short_reason(f)
        reason = hr_detail.category_reason(f)
        assert "." not in phrase.replace(",", "") and len(phrase) <= 90
        assert _numbers(phrase) <= _numbers(reason), (phrase, reason)
        assert phrase.endswith(phrase_end), phrase
    # syarat jurusan yang tidak tertulis
    gates = {"jurusan": {"status": "Perlu ditinjau", "alasan": "jurusan tidak tertulis"},
             "pengalaman": EXP_OK}  # fmt: skip
    f = hr_detail.Facts(make_detail("Perlu ditinjau", gates, [], 60.0), CRITERIA)
    assert hr_detail.short_reason(f) == "jurusan tidak tertulis di CV"
    assert "Jurusan tidak tertulis di CV" in hr_detail.category_reason(f)


def test_profile_points_one_or_two_numbers() -> None:
    detail = notice_detail("Shortlist", EXP_OK, [], 82.0)
    detail["ekstraksi"]["data"]["education"] = [
        {"jenjang": "S1", "jurusan": "Arsitektur (Teknik)", "status": "masih_kuliah"}
    ]
    f = hr_detail.Facts(detail, CRITERIA)
    assert hr_detail.profile_points(detail, f) == [
        "8,9 tahun pengalaman arsitektur", "Posisi terakhir: Interior Designer",
        "S1 Arsitektur, Teknik, masih kuliah"]  # fmt: skip
    detail["skor"]["bulan"] = {"relevan": 14, "sebagian": 10, "total": 70}
    f = hr_detail.Facts(detail, CRITERIA)
    assert (
        hr_detail.profile_points(detail, f)[0] == "5,8 tahun kerja, 2,0 tahun di bidang arsitektur"
    )
    assert "(Jan 2020" not in " ".join(hr_detail.profile_points(detail, f))  # tanpa periode


def test_review_advice_depends_on_score() -> None:
    gates = {"jurusan": MAJOR_OK, "pengalaman": EXP_REVIEW}
    low = hr_detail.detail_extras(make_detail("Perlu ditinjau", gates, REVIEW_FLAGS, 60.0))
    advice = low["ringkasan"]["tindakan"]
    assert advice == ["Tinjau pengalaman konstruksi dan hal lain yang perlu dikonfirmasi "
                      "sebelum menghubungi kandidat."]  # fmt: skip
    assert not any("masih ragu" in a or "telepon" in a for a in advice)
    high = hr_detail.detail_extras(make_detail("Perlu ditinjau", gates, REVIEW_FLAGS, 75.0))
    assert high["ringkasan"]["tindakan"][0].startswith("Kandidat kuat. Jadwalkan telepon")


def test_notification_in_demo_mode_hides_name_and_company() -> None:
    from app.worker import stored_notice
    from screening.notify import render_action_card

    detail = notice_detail("Perlu ditinjau", EXP_REVIEW, REVIEW_FLAGS, 64.0)
    detail["ekstraksi"]["data"]["experiences"][0]["jabatan"] = "Studio Rekaan Satu Staff"
    detail["ekstraksi"]["data"]["experiences"][0]["selesai"] = "present"
    card = render_action_card(stored_notice(detail, demo=True), "http://d")["actionCard"]
    text = card["title"] + card["text"]
    assert card["title"] == "Perlu ditinjau: Kandidat 3"
    assert "- **Nama:** Kandidat 3" in card["text"] and "Pertanyaan wawancara" in card["text"]
    assert "Rina" not in text and "Rekaan" not in text and "Perusahaan A" in text
