"""Bukti pemakaian tools dari teks CV yang sudah disamarkan (PRD 5.2), TANPA LLM.

Per tool lowongan:
- "pengalaman": disebut di bagian pengalaman kerja/proyek;
- "skill": hanya disebut di luar bagian itu (daftar skill, keahlian, profil/ringkasan);
- "tidak": tidak disebut.

Bagian CV dikenali dari judul bagian:
- satu baris penuh yang hurufnya cocok dengan daftar judul (huruf besar/kecil, spasi,
  dan tanda baca diabaikan, jadi "W O R K  E X P E R I E N C E" dan "PROJECT :" dikenali);
- atau judul profil JobStreet di awal baris yang langsung diikuti isi
  ("Riwayat karier ...", "Keahlian ..."; huruf pertama harus kapital, supaya baris
  lanjutan kalimat seperti "bahasa ..." tidak dianggap judul).
Baris "Label: isi" (mis. "Software: AutoCAD" di deskripsi pekerjaan) TIDAK mengganti
bagian. Teks sebelum judul pertama dianggap bukan pengalaman kerja.
"""

from __future__ import annotations

import re

from screening.schema import Criteria

EXPERIENCE, SKILL, ABSENT = "pengalaman", "skill", "tidak"
EVIDENCE_LABELS = {
    EXPERIENCE: "di pengalaman kerja",
    SKILL: "hanya di daftar skill",
    ABSENT: "tidak disebut",
}
_RANK = {ABSENT: 0, SKILL: 1, EXPERIENCE: 2}

EXPERIENCE_HEADINGS = {
    "experience", "experiences", "workexperience", "workexperiences",
    "professionalexperience", "professionalexperiences", "employmenthistory",
    "workhistory", "careerhistory", "projectexperience", "internship", "internships",
    "project", "projects", "freelanceproject", "freelanceprojects", "portfolio",
    "pengalaman", "pengalamankerja", "riwayatpekerjaan", "riwayatkarier", "riwayatkarir",
    "proyek", "magang", "portofolio",
}  # fmt: skip
OTHER_HEADINGS = {
    "about", "aboutme", "profile", "profil", "summary", "ringkasan", "objective",
    "education", "educationlevel", "formaleducation", "nonformaleducation", "pendidikan",
    "skills", "skill", "keahlian", "softskills", "hardskills", "softandhardskills",
    "technicalskills", "software", "tools", "areaofexpertise", "expertise",
    "awards", "achievements", "keyachievements", "penghargaan", "prestasi",
    "organizationalexperience", "organisationalexperience", "pengalamanorganisasi",
    "organisasi", "organization", "certifications", "certification", "sertifikasi",
    "lisensisertifikasi", "languages", "language", "bahasa", "additionalinformation",
    "interests", "hobbies", "references", "contact", "kontak", "training", "pelatihan",
    "courses",
}  # fmt: skip
# Judul yang boleh diikuti isi di baris yang sama (profil JobStreet), peka huruf besar.
INLINE_HEADINGS = ("Riwayat karier", "Ringkasan", "Keahlian", "Pendidikan", "Bahasa")


def _key(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.lower())


def heading_kind(line: str) -> str | None:
    """EXPERIENCE, "lain", atau None bila baris ini bukan judul bagian."""
    stripped = line.strip()
    candidates = [stripped] + [h for h in INLINE_HEADINGS if re.match(rf"{h}(\s|$)", stripped)]
    for text in candidates:
        key = _key(text)
        if len(text) <= 60 and key in EXPERIENCE_HEADINGS:
            return EXPERIENCE
        if len(text) <= 60 and key in OTHER_HEADINGS:
            return "lain"
    return None


def line_sections(text: str) -> list[bool]:
    """Per baris: True bila berada di bagian pengalaman kerja/proyek."""
    inside, out = False, []
    for line in text.split("\n"):
        kind = heading_kind(line)
        if kind is not None:
            inside = kind == EXPERIENCE
        out.append(inside)
    return out


def tool_pattern(names: list[str]) -> re.Pattern[str]:
    """Regex satu tool dari nama dan aliasnya; spasi di alias boleh ada atau tidak."""
    parts = sorted({re.escape(n.lower()).replace(r"\ ", r"\s*") for n in names}, key=len,
                   reverse=True)  # fmt: skip
    return re.compile(rf"(?<![a-z0-9])(?:{'|'.join(parts)})(?![a-z0-9])", re.IGNORECASE)


def tool_evidence(masked_text: str, criteria: Criteria) -> dict[str, str]:
    """Sumber bukti terkuat per tool lowongan."""
    lines = masked_text.split("\n")
    sections = line_sections(masked_text)
    evidence: dict[str, str] = {}
    for name, rule in criteria.tools.items():
        pattern = tool_pattern([name, *rule.alias])
        best = ABSENT
        for line, in_experience in zip(lines, sections, strict=True):
            if pattern.search(line):
                found = EXPERIENCE if in_experience else SKILL
                best = max(best, found, key=_RANK.__getitem__)
        evidence[name] = best
    return evidence
