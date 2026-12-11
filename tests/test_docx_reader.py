"""Test pembacaan DOCX. Semua DOCX dibuat di dalam test dengan data rekaan."""

from __future__ import annotations

import io
import zipfile

import pytest
from docx import Document
from lxml import etree

from screening.docx_reader import DOC, DOCX, PDF, detect_format, read_docx_bytes
from screening.pipeline import InvalidPdfError, UnsupportedFormatError, _read
from tests.test_api import make_pdf, post, submit
from tests.test_assess import CV

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
V = "urn:schemas-microsoft-com:vml"
WPS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"


def to_bytes(document) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def text_box_run(text: str, *, with_fallback: bool) -> etree._Element:
    """Run berisi kotak teks: versi Word modern (wps) dan, bila diminta, Fallback VML
    dengan isi yang sama, seperti yang ditulis Word."""
    box = f'<w:txbxContent xmlns:w="{W}"><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:txbxContent>'
    modern = f'<wps:txbx xmlns:wps="{WPS}">{box}</wps:txbx>'
    vml = f"<v:shape><v:textbox>{box}</v:textbox></v:shape>"
    if not with_fallback:
        xml = f'<w:r xmlns:w="{W}" xmlns:v="{V}"><w:pict>{vml}</w:pict></w:r>'
    else:
        xml = (f'<w:r xmlns:w="{W}" xmlns:mc="{MC}"><mc:AlternateContent>'
               f'<mc:Choice Requires="wps">{modern}</mc:Choice>'
               f'<mc:Fallback><w:pict xmlns:v="{V}">{vml}</w:pict>'
               f"</mc:Fallback></mc:AlternateContent></w:r>")  # fmt: skip
    return etree.fromstring(xml)


@pytest.fixture
def cv_docx() -> bytes:
    """CV rekaan: header, paragraf, tabel (sel gabungan + tabel bersarang), kotak teks, footer."""
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Rina Kartika | rina@contoh.test"
    doc.add_paragraph("Rina Kartika")
    doc.add_paragraph("PENGALAMAN")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "Site Architect di PT Bangun"
    table.cell(1, 0).text = "Jan 2022 - Saat ini"
    inner = table.cell(1, 1).add_table(rows=1, cols=1)
    inner.cell(0, 0).text = "Supervisi pembangunan"
    after = doc.add_paragraph("KEAHLIAN")
    after._p.append(text_box_run("AutoCAD, SketchUp", with_fallback=True))
    doc.add_paragraph("Portofolio")._p.append(text_box_run("Revit", with_fallback=False))
    doc.sections[0].footer.paragraphs[0].text = "Halaman 1"
    return to_bytes(doc)


def test_reading_order_tables_text_boxes_header_footer(cv_docx: bytes) -> None:
    result = read_docx_bytes(cv_docx)
    lines = result.text.split("\n")
    assert lines == [
        "Rina Kartika | rina@contoh.test",  # header lebih dulu
        "Rina Kartika",
        "PENGALAMAN",
        "Site Architect di PT Bangun",  # sel gabungan tidak diulang
        "Jan 2022 - Saat ini | Supervisi pembangunan",  # tabel bersarang di dalam sel
        "KEAHLIAN",
        "AutoCAD, SketchUp",  # kotak teks: Fallback VML tidak membuat duplikat
        "Portofolio",
        "Revit",  # kotak teks VML saja
        "Halaman 1",  # footer terakhir
    ]
    assert result.layout == "docx" and result.page_count == 1 and not result.needs_ocr


def test_detect_format(cv_docx: bytes) -> None:
    assert detect_format(make_pdf("halo")) == PDF
    assert detect_format(cv_docx) == DOCX
    assert detect_format(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100) == DOC
    assert detect_format(b"teks biasa") is None
    plain_zip = io.BytesIO()
    with zipfile.ZipFile(plain_zip, "w") as archive:
        archive.writestr("isi.txt", "bukan docx")
    assert detect_format(plain_zip.getvalue()) is None


@pytest.mark.parametrize(
    ("data", "error", "message"),
    [
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100, UnsupportedFormatError, ".doc lama"),
        (b"{\\rtf1 dokumen rtf}", UnsupportedFormatError, "kirim PDF atau DOCX"),
        (b"teks biasa", UnsupportedFormatError, "kirim PDF atau DOCX"),
        (to_bytes(Document()), InvalidPdfError, "DOCX tidak berisi teks"),
    ],
)
def test_unsupported_or_empty_files_rejected(data: bytes, error: type, message: str) -> None:
    with pytest.raises(error, match=message):
        _read(data)


def test_zip_bomb_rejected(cv_docx: bytes) -> None:
    buffer = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(cv_docx)) as source,
        zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for item in source.infolist():
            target.writestr(item, source.read(item))
        target.writestr("word/media/besar.bin", b"\x00" * (51 * 1024 * 1024))
    assert len(buffer.getvalue()) < 1024 * 1024  # kecil saat dikompres
    with pytest.raises(InvalidPdfError, match="terlalu besar"):
        _read(buffer.getvalue())


def cv_as_docx(text: str) -> bytes:
    doc = Document()
    for line in text.strip().split("\n"):
        doc.add_paragraph(line)
    return to_bytes(doc)


def test_ingest_docx_uses_same_pipeline(setup) -> None:
    client, repo, *_ = setup
    pdf = submit(client, make_pdf(CV))
    docx = submit(client, cv_as_docx(CV))
    assert docx["kategori"] == pdf["kategori"] and docx["skor"] == pdf["skor"]
    steps = [s.langkah for s in repo.steps[docx["kandidat_id"]]]
    assert steps[:7] == ["baca_pdf", "samarkan", "deteksi_bahasa", "ekstraksi", "penilaian",
                         "embedding", "skor"]  # fmt: skip
    assert "rina@gmail.com" not in repo.rows[docx["kandidat_id"]]["ekstraksi"]["teks_tersamar"]


@pytest.mark.parametrize(
    ("data", "pesan"),
    [
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100, ".doc lama tidak didukung"),
        (b"teks biasa saja", "kirim PDF atau DOCX"),
    ],
)
def test_ingest_rejects_doc_and_other_files(setup, data: bytes, pesan: str) -> None:
    client, repo, *_ = setup
    response = post(client, data)
    assert response.status_code == 422 and pesan in response.json()["detail"]["pesan"]
    assert repo.queue == {}  # ditolak langsung, tidak masuk antrean
