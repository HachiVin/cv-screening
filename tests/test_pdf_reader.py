"""Test pengurutan blok memakai data blok buatan (CV asli tidak di-commit)."""

import random
from pathlib import Path

import pymupdf

from screening.pdf_reader import Block, join_blocks, order_blocks, read_pdf

LINE_H = 12.0


def line(x0: float, y0: float, x1: float, text: str) -> Block:
    return Block(x0, y0, x1, y0 + LINE_H, text)


def texts(blocks: list[Block]) -> list[str]:
    return [b.text for b in blocks]


def shuffled(blocks: list[Block]) -> list[Block]:
    copy = list(blocks)
    random.Random(7).shuffle(copy)
    return copy


def test_single_column_top_to_bottom() -> None:
    blocks = [line(40, 40 + i * 15, 550, f"baris {i}") for i in range(6)]
    ordered, multi = order_blocks(shuffled(blocks))
    assert texts(ordered) == [f"baris {i}" for i in range(6)]
    assert multi is False


def test_right_aligned_date_stays_with_its_entry() -> None:
    blocks = [
        line(40, 40, 200, "PENGALAMAN"),
        line(40, 60, 200, "PT Satu"),
        line(40, 74, 200, "Drafter"),
        line(450, 66, 560, "(Jan 2022 - Present)"),
        line(40, 92, 560, "Menggambar denah dan detail."),
        line(40, 120, 200, "PT Dua"),
        line(40, 134, 200, "Architect"),
        line(450, 126, 560, "(Jun 2019 - Aug 2019)"),
        line(40, 152, 560, "Supervisi pembangunan rumah."),
    ]
    ordered, multi = order_blocks(shuffled(blocks))
    assert texts(ordered) == texts(blocks)
    assert multi is False


def test_two_columns_left_then_right() -> None:
    header = [line(40, 20, 560, "NAMA KANDIDAT")]
    left = [line(40, 60 + i * 14, 250, f"kiri {i}") for i in range(6)]
    right = [line(300, 64 + i * 14, 560, f"kanan {i}") for i in range(4)]
    footer = [line(40, 200, 560, "catatan kaki selebar halaman")]
    ordered, multi = order_blocks(shuffled(header + left + right + footer))
    assert texts(ordered) == texts(header + left + right + footer)
    assert multi is True


def test_heading_after_columns_is_not_pulled_into_column() -> None:
    left = [line(40, 60 + i * 14, 180, f"kiri {i}") for i in range(3)]
    right = [line(220, 60 + i * 14, 560, f"kanan {i}") for i in range(3)]
    heading = [line(40, 120, 160, "JUDUL BERIKUTNYA")]
    body = [line(40, 140, 560, "isi selebar halaman")]
    ordered, _ = order_blocks(shuffled(left + right + heading + body))
    assert texts(ordered) == texts(left + right + heading + body)


def test_margin_labels_read_with_their_content() -> None:
    blocks = [
        line(40, 40, 100, "Keahlian"),
        line(200, 40, 550, "AutoCAD, SketchUp,"),
        line(200, 54, 400, "Revit"),
        line(40, 100, 100, "Bahasa"),
        line(200, 100, 400, "Indonesia, English"),
        line(40, 150, 110, "Pendidikan"),
        line(200, 150, 550, "Sarjana Arsitektur"),
    ]
    ordered, multi = order_blocks(shuffled(blocks))
    assert texts(ordered) == texts(blocks)
    assert multi is False


def test_join_same_row_with_space() -> None:
    blocks = [
        line(40, 40, 100, "Borobudur"),
        line(115, 40, 170, "University"),
        line(40, 56, 200, "Architecture"),
    ]
    assert join_blocks(blocks) == "Borobudur University\nArchitecture"


def test_empty_blocks_dropped() -> None:
    ordered, _ = order_blocks([line(40, 40, 50, " "), line(40, 60, 300, "isi")])
    assert texts(ordered) == ["isi"]


def test_text_pdf_counts(tmp_path: Path) -> None:
    path = tmp_path / "teks.pdf"
    with pymupdf.open() as doc:
        for i in range(2):
            page = doc.new_page()
            page.insert_text((72, 72), f"Halaman {i} berisi teks pengalaman kerja arsitek " * 2)
        doc.save(path)
    result = read_pdf(path)
    assert result.page_count == 2
    assert result.char_count == len(result.text) > 100
    assert result.needs_ocr is False


def test_scanned_pdf_needs_ocr(tmp_path: Path) -> None:
    path = tmp_path / "scan.pdf"
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 50, 50), False)
    pix.clear_with(200)
    with pymupdf.open() as doc:
        doc.new_page().insert_image(pymupdf.Rect(50, 50, 300, 300), pixmap=pix)
        doc.save(path)
    result = read_pdf(path)
    assert result.needs_ocr is True
    assert result.char_count == 0
    assert result.pages[0].has_images is True


def test_read_pdf_bytes_matches_path(tmp_path: Path) -> None:
    from screening.pdf_reader import read_pdf_bytes

    path = tmp_path / "teks.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Pengalaman kerja arsitek di proyek rumah " * 3)
        doc.save(path)
    assert read_pdf_bytes(path.read_bytes()).text == read_pdf(path).text


def test_read_pdf_bytes_rejects_non_pdf() -> None:
    import pytest

    from screening.pdf_reader import read_pdf_bytes

    with pytest.raises(ValueError):
        read_pdf_bytes(b"bukan pdf sama sekali")


# ---------------------------------------------------------------- OCR (D3)


def mixed_pdf(path: Path) -> None:
    """Halaman 1 berteks, halaman 2 hanya gambar (hasil pindai)."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 50, 50), False)
    pix.clear_with(200)
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Halaman satu berisi teks pengalaman kerja " * 3)
        doc.new_page().insert_image(pymupdf.Rect(50, 50, 300, 300), pixmap=pix)
        doc.save(path)


def test_ocr_only_for_pages_without_text(tmp_path: Path) -> None:
    path = tmp_path / "campur.pdf"
    mixed_pdf(path)
    seen: list[int] = []

    def fake_ocr(page, page_no):
        seen.append(page_no)
        return [Block(72, 72, 400, 84, "Teks hasil OCR dari halaman pindaian", page_no)]

    result = read_pdf(path, ocr=fake_ocr)
    assert seen == [1]  # halaman berteks tidak di-OCR
    assert result.ocr_pages == [2] and len(result.ocr_seconds) == 1
    assert "Teks hasil OCR" in result.text and not result.needs_ocr


def test_ocr_without_result_still_needs_ocr(tmp_path: Path) -> None:
    path = tmp_path / "scan.pdf"
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 50, 50), False)
    pix.clear_with(200)
    with pymupdf.open() as doc:
        doc.new_page().insert_image(pymupdf.Rect(50, 50, 300, 300), pixmap=pix)
        doc.save(path)
    result = read_pdf(path, ocr=lambda page, page_no: [])
    assert result.needs_ocr and result.ocr_pages == []


def test_real_tesseract_reads_image_only_page(tmp_path: Path) -> None:
    """Hanya jalan bila Tesseract terpasang (container app)."""
    import pytest

    from screening.pdf_reader import default_ocr

    ocr = default_ocr()
    if ocr is None:
        pytest.skip("Tesseract tidak terpasang")
    with pymupdf.open() as src:
        src.new_page().insert_text((72, 100), "Junior Architect AutoCAD Revit", fontsize=20)
        pix = src[0].get_pixmap(dpi=200)
    path = tmp_path / "gambar.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_image(page.rect, pixmap=pix)
        doc.save(path)
    result = read_pdf(path, ocr=ocr)
    assert result.ocr_pages == [1] and "AutoCAD" in result.text
