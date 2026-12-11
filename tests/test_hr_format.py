"""Format angka Indonesia, huruf kapital jabatan, dan label HR (tampilan saja)."""

from __future__ import annotations

import pytest

from app import hr


@pytest.mark.parametrize(("value", "text"), [(80, "80,0"), (49.94, "49,9"), (40.05, "40,0"),
                                            (None, "-")])  # fmt: skip
def test_score_one_decimal_with_comma(value, text) -> None:
    assert hr.fmt_score(value) == text


@pytest.mark.parametrize(("value", "text"), [(20.0, "20%"), (66.67, "67%"), (0, "0%")])
def test_percent_without_decimals(value, text) -> None:
    assert hr.fmt_pct(value) == text


def test_plain_number_uses_comma() -> None:
    assert (hr.fmt_num(47.5), hr.fmt_num(24.0), hr.fmt_num(0.5)) == ("47,5", "24", "0,5")


@pytest.mark.parametrize(("raw", "pretty"), [
    ("DRAFTER- TESTING TECHNICAL", "Drafter – Testing Technical"),
    ("desain interior", "Desain Interior"), ("QC Engineer", "QC Engineer"),
    ("3D visualizer (BIM)", "3D Visualizer (BIM)"), (None, "-"),
])  # fmt: skip
def test_title_case_for_display(raw, pretty) -> None:
    assert hr.title_case(raw) == pretty


def test_period_and_job_type() -> None:
    assert hr.period_text("2023-09", "present") == "Sep 2023 – sekarang"
    assert hr.period_text("2019", None) == "2019 – ?"
    assert hr.job_type("tidak_diketahui") == "" and hr.job_type("penuh_waktu") == "penuh waktu"


def test_hr_labels_and_join() -> None:
    assert hr.RELEVANCE == {"relevan": "Desain & konstruksi", "sebagian": "Desain saja",
                            "tidak": "Tidak terkait"}  # fmt: skip
    assert hr.join_id(["A"]) == "A" and hr.join_id(["A", "B"]) == "A dan B"
    assert hr.join_id(["A", "B", "C"]) == "A, B, dan C"
    assert all(len(title) <= 40 for title in hr.TITLES.values())


def test_top_concern_skips_routine_and_orders_by_importance() -> None:
    flags = ["status pendidikan: masih kuliah (Arsitektur)",
             "Pengalaman design & build belum terbukti di CV (relevan 14 bulan, x)",
             "Ketersediaan bergabung segera: konfirmasi saat wawancara"]  # fmt: skip
    assert hr.top_concern(flags) == {"judul": "Pengalaman konstruksi belum tertulis",
                                     "lainnya": 1}  # fmt: skip
    assert hr.top_concern(["konfirmasi soft skill saat wawancara: kreatif"])["judul"] == ""


def test_title_case_tidies_loose_dash_and_keeps_hyphenated_words() -> None:
    assert hr.title_case("Drafter- Testing Technical") == "Drafter – Testing Technical"
    assert hr.title_case("drafter -testing") == "Drafter – Testing"
    assert hr.title_case("SEMI-SENIOR drafter") == "Semi-Senior Drafter"
    assert hr.title_case("QC - site") == "QC – Site"


def test_empty_job_title_and_reason_capitalized() -> None:
    assert hr.job_title(None) == hr.job_title("-") == hr.job_title(" ") == "Jabatan tidak tertulis"
    assert hr.job_title("drafter- testing") == "Drafter – Testing"
    assert hr.sentence_case("terlibat desain dan supervisi QC") == (
        "Terlibat desain dan supervisi QC")  # fmt: skip
    assert hr.sentence_case("") == "" and hr.sentence_case(None) == ""
