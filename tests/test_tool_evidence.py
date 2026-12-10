"""Bukti pemakaian tools dari teks tersamar (tanpa LLM). Semua teks rekaan."""

from __future__ import annotations

import pytest

from screening.schema import load_criteria
from screening.tool_evidence import EXPERIENCE, heading_kind, line_sections, tool_evidence

CRITERIA = load_criteria("criteria/junior_architect.json")


def evidence(text: str) -> dict[str, str]:
    return tool_evidence(text, CRITERIA)


def test_experience_vs_skill_list_vs_absent() -> None:
    text = (
        "[NAMA]\nEXPERIENCES\nJunior Architect di PT Rekaan\n"
        "Drew working drawings using Auto CAD and Sketch Up.\n"
        "SKILLS\nAutoCAD, SketchUp, Revit"
    )
    assert evidence(text) == {"AutoCAD": "pengalaman", "SketchUp": "pengalaman", "Revit": "skill"}
    assert evidence("[NAMA]\nPENGALAMAN\nDrafter") == {
        "AutoCAD": "tidak", "SketchUp": "tidak", "Revit": "tidak",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("mention", "tool"),
    [("Sketch Up", "SketchUp"), ("skechup", "SketchUp"), ("3D SketchUp", "SketchUp"),
     ("Auto CAD", "AutoCAD"), ("Autodesk AutoCAD", "AutoCAD"), ("AUTOCAD", "AutoCAD"),
     ("Revit Architecture", "Revit")],
)  # fmt: skip
def test_spelling_variants_normalized(mention: str, tool: str) -> None:
    assert evidence(f"PENGALAMAN KERJA\nModel dibuat dengan {mention}.")[tool] == "pengalaman"


def test_no_partial_word_match() -> None:
    assert evidence("PROJECTS\nRevitalisasi taman kota")["Revit"] == "tidak"


def test_letter_spaced_and_project_headings() -> None:
    text = (
        "P R O F I L E\nI can use AutoCAD.\nW O R K  E X P E R I E N C E\nDrafter\n"
        "PROJECT :\nRumah tinggal, gambar kerja SketchUp\nS O F T  A N D  H A R D  S K I L L S\n"
        "Revit"
    )
    assert evidence(text) == {"AutoCAD": "skill", "SketchUp": "pengalaman", "Revit": "skill"}


def test_jobstreet_inline_headings() -> None:
    text = (
        "Ringkasan Saya terbiasa memakai Revit.\nRiwayat karier Drafter di CV Rekaan\n"
        "• Membuat gambar dengan AutoCAD\nKeahlian SketchUp, Revit\nBahasa Indonesia"
    )
    assert evidence(text) == {"AutoCAD": "pengalaman", "SketchUp": "skill", "Revit": "skill"}


def test_label_line_inside_job_and_lowercase_continuation_keep_section() -> None:
    text = (
        "WORK EXPERIENCE\nDrafter di PT Rekaan\nSoftware: AutoCAD\n"
        "menyiapkan dokumen dan\nbahasa teknis untuk tim, memakai SketchUp"
    )
    assert line_sections(text) == [True] * 5
    assert evidence(text)["AutoCAD"] == "pengalaman" and evidence(text)["SketchUp"] == "pengalaman"


def test_mentions_before_first_heading_are_not_experience() -> None:
    assert evidence("[NAMA]\nArsitek, mahir AutoCAD\nEDUCATION\nS1")["AutoCAD"] == "skill"


@pytest.mark.parametrize(
    ("line", "kind"),
    [("Work Experiences", EXPERIENCE), ("FREELANCE PROJECT", EXPERIENCE),
     ("Organisational Experience", "lain"), ("Education Level", "lain"),
     ("Pendidikan Sarjana Arsitektur", "lain"), ("PT. REKAAN INDONESIA", None),
     ("Membuat gambar kerja", None)],
)  # fmt: skip
def test_heading_kind(line: str, kind: str | None) -> None:
    assert heading_kind(line) == kind
