"""Baca CV .docx (python-docx) menjadi teks dengan urutan dokumen.

Urutan: header (setiap bagian, tanpa duplikat) → isi dokumen (paragraf dan tabel
sesuai urutan, termasuk tabel bersarang dan kotak teks) → footer. Hasilnya berbentuk
`PdfText` supaya masuk ke pipeline yang sama (samarkan → ekstraksi → penilaian → skor).

Format dikenali dari isi berkas, bukan dari ekstensi. `.doc` lama (OLE) ditolak
dengan pesan yang jelas.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator

from docx import Document
from docx.oxml.ns import qn

from screening.pdf_reader import PageInfo, PdfText

DOCX, PDF, DOC = "docx", "pdf", "doc"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
MAX_UNZIPPED_BYTES = 50 * 1024 * 1024  # cegah zip bomb (berkas unggahan maks. 10 MB)
_P, _TBL, _TXBX = qn("w:p"), qn("w:tbl"), qn("w:txbxContent")
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


class DocxText(PdfText):
    """Hasil baca DOCX; layout ditandai 'docx' (tidak ada kolom halaman)."""

    @property
    def layout(self) -> str:
        return DOCX


def detect_format(data: bytes) -> str | None:
    """'pdf', 'docx', 'doc', atau None bila tidak dikenali."""
    if b"%PDF" in data[:1024]:
        return PDF
    if data.startswith(OLE_MAGIC):
        return DOC
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if "word/document.xml" in archive.namelist():
                    return DOCX
        except zipfile.BadZipFile:
            return None
    return None


def read_docx_bytes(data: bytes) -> DocxText:
    """Baca DOCX dari isi berkas. ValueError bila rusak, terlalu besar, atau tanpa teks."""
    _check_zip(data)
    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 - python-docx/lxml punya banyak jenis error
        raise ValueError(f"file bukan DOCX yang bisa dibaca: {type(exc).__name__}") from exc
    parts = [
        *_unique(_header_footer_texts(document, "header")),
        *_block_texts(document.element.body),
        *_unique(_header_footer_texts(document, "footer")),
    ]
    text = "\n".join(line for line in parts if line.strip())
    if not text.strip():
        raise ValueError("DOCX tidak berisi teks")
    page = PageInfo(page=0, layout=DOCX, has_text=True, has_images=False)
    return DocxText(text, 1, len(text), False, [page], [])


def _check_zip(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            total = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile as exc:
        raise ValueError("file bukan DOCX yang bisa dibaca") from exc
    if total > MAX_UNZIPPED_BYTES:
        raise ValueError("isi DOCX terlalu besar setelah diekstrak")


def _header_footer_texts(document, kind: str) -> Iterator[str]:
    """Teks header/footer semua bagian dokumen (termasuk halaman pertama berbeda)."""
    for section in document.sections:
        parts = [getattr(section, kind)]
        if section.different_first_page_header_footer:
            parts.append(getattr(section, f"first_page_{kind}"))
        for part in parts:
            if part.is_linked_to_previous and section is not document.sections[0]:
                continue
            yield "\n".join(_block_texts(part._element))


def _block_texts(parent) -> Iterator[str]:
    """Paragraf dan tabel anak langsung `parent`, sesuai urutan di dokumen."""
    for child in parent.iterchildren():
        if child.tag == _P:
            yield _paragraph_text(child)
            for box in _text_boxes(child):
                yield from _block_texts(box)
        elif child.tag == _TBL:
            yield from _table_texts(child)


def _inside(node, tags: tuple[str, ...], stop) -> bool:
    """True bila ada leluhur `node` bertag `tags` sebelum mencapai `stop`."""
    for ancestor in node.iterancestors():
        if ancestor is stop:
            return False
        if ancestor.tag in tags:
            return True
    return False


_T, _TAB, _BR = qn("w:t"), qn("w:tab"), qn("w:br")


def _paragraph_text(p) -> str:
    """Teks paragraf (run dan hyperlink), tanpa isi kotak teks (dibaca terpisah)."""
    out = []
    for node in p.iter(_T, _TAB, _BR):
        if _inside(node, (_TXBX,), p):
            continue
        if node.tag == _T:
            out.append(node.text or "")
        else:
            out.append(" " if node.tag == _TAB else "\n")
    return "".join(out).strip()


def _text_boxes(p) -> Iterator:
    """Kotak teks langsung di paragraf ini. Versi Fallback (VML) dilewati supaya tidak
    dobel; kotak bersarang dibaca lewat kotak induknya."""
    for box in p.iter(_TXBX):
        if not _inside(box, (_FALLBACK, _TXBX), p):
            yield box


def _table_texts(tbl) -> Iterator[str]:
    """Satu baris per baris tabel, sel dipisah ' | '. Sel gabungan tidak diulang."""
    for row in tbl.iterchildren(qn("w:tr")):
        cells: list[str] = []
        for tc in row.iterchildren(qn("w:tc")):
            text = "\n".join(t for t in _block_texts(tc) if t.strip())
            if text and (not cells or cells[-1] != text):
                cells.append(text)
        if cells:
            yield " | ".join(cells)


def _unique(texts: Iterator[str]) -> list[str]:
    seen: list[str] = []
    for text in texts:
        if text.strip() and text not in seen:
            seen.append(text)
    return seen
