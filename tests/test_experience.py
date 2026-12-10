"""Test hitung bulan pengalaman (PRD 6.1) dengan data buatan."""

from datetime import date

from screening.experience import LabeledJob, count_months

TODAY = date(2026, 12, 10)


def job(label: str, start: str | None, end: str | None, name: str = "x") -> LabeledJob:
    return LabeledJob(name, label, start, end)


def test_inclusive_months() -> None:
    result = count_months([job("relevan", "2022-09", "2022-12")], TODAY)
    assert result.relevan == 4  # Sep-Des = 4 bulan, sama dengan Jobstreet


def test_overlap_same_label_counted_once() -> None:
    result = count_months(
        [job("relevan", "2020-01", "2020-12"), job("relevan", "2020-07", "2021-06")], TODAY
    )
    assert result.relevan == 18
    assert result.overlap == 6


def test_highest_label_wins_per_month() -> None:
    result = count_months(
        [job("sebagian", "2020-01", "2020-12"), job("relevan", "2020-07", "2020-09")], TODAY
    )
    assert (result.relevan, result.sebagian, result.total) == (3, 9, 12)


def test_long_mixed_history() -> None:
    """Pola CV 1 dibuat ulang: satu pekerjaan panjang menumpuk hampir semua pekerjaan lain."""
    jobs = [
        job("sebagian", "2023-09", "present", "interior designer"),
        job("sebagian", "2023-01", "2023-09", "drafter"),
        job("sebagian", "2018-02", "2023-09", "studio panjang"),
        job("tidak", "2022-09", "2022-12", "quality control"),
        job("sebagian", "2020-01", "2020-05", "desain interior"),
        job("relevan", "2018-06", "2019-07", "kontraktor"),
    ]
    result = count_months(jobs, TODAY)
    assert result.total == 107  # Feb 2018 - Des 2026
    assert result.relevan == 14  # bulan kontraktor menang atas studio (sebagian)
    assert result.sebagian == 93  # bulan QC tertutup studio (sebagian > tidak)
    assert result.tidak == 0
    assert result.overlap == 32
    assert result.relevan + result.sebagian == result.total


def test_present_until_processing_month() -> None:
    result = count_months([job("relevan", "2026-01", "present")], TODAY)
    assert result.relevan == 12


def test_future_end_is_clipped() -> None:
    result = count_months([job("relevan", "2026-11", "2027-05")], TODAY)
    assert result.relevan == 2


def test_year_precision_is_conservative() -> None:
    result = count_months([job("sebagian", "2021", "2023")], TODAY)
    assert result.sebagian == 14  # Des 2021 - Jan 2023
    assert result.uncertain == 22
    assert any("tidak pasti" in note for note in result.notes)


def test_year_precision_same_year_counts_one_month() -> None:
    assert count_months([job("relevan", "2021", "2021")], TODAY).relevan == 1
    assert count_months([job("relevan", "2021", "2021-05")], TODAY).relevan == 1


def test_year_start_until_present() -> None:
    result = count_months([job("relevan", "2023", "present")], TODAY)
    assert result.relevan == 37  # Des 2023 - Des 2026


def test_missing_dates_not_counted_and_noted() -> None:
    result = count_months([job("relevan", None, "2020-01"), job("relevan", "2020-01", None)], TODAY)
    assert result.relevan == 0
    assert len(result.notes) == 2
