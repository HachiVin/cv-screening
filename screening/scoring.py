"""Gerbang, skor, kategori, alasan, dan tanda (PRD 5). Kode murni, tanpa LLM.

Semua angka (bobot, ambang, kata kunci jurusan, bobot tools) dibaca dari file
kriteria. LLM hanya menyumbang label relevansi dan nilai rubrik (assess.py).
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from pathlib import Path

from screening.experience import ExperienceMonths, LabeledJob, count_months
from screening.schema import Criteria, CvExtraction, Education
from screening.tool_evidence import ABSENT, EVIDENCE_LABELS, SKILL, tool_evidence

PASS, REVIEW, FAIL = "Lolos", "Perlu ditinjau", "Gugur"
# Versi aturan penilaian; disimpan di skor.versi_penilaian. Naikkan bila cara hitung berubah.
# v2: tools dari bukti pemakaian; v2.1: zona dekat ambang (PRD 5.3);
# v2.2: kutipan yang tidak ditemukan diulang sekali (PRD 5.2)
SCORING_VERSION = "v2.2"
SHORTLIST, CAT_REVIEW, REJECT = "Shortlist", "Perlu ditinjau", "Tidak lolos"
UNFINISHED_STATUS = {"masih_kuliah": "masih kuliah", "perkiraan_lulus": "perkiraan lulus"}
GRADUATION_PASSED = "perkiraan lulus sudah lewat"  # tahun perkiraan lulus < tahun proses
YEAR_RE = re.compile(r"(?<!\d)(19[5-9]\d|20\d\d)(?!\d)")


@dataclass
class Gate:
    """Hasil satu gerbang."""

    status: str
    alasan: str


@dataclass
class MajorFit:
    """Kesesuaian jurusan terbaik dari semua pendidikan."""

    kelas: str | None  # "sesuai_penuh", "terkait", "lainnya", atau None (tidak tertulis)
    skor: float
    jurusan: str | None


@dataclass
class ScoreResult:
    """Hasil akhir satu kandidat."""

    months: ExperienceMonths
    effective_months: float
    gates: dict[str, Gate]
    components: dict[str, float]  # nilai 0-100 per komponen
    total: float
    category: str
    reasons: list[str]
    flags: list[str]
    tools: list[str]
    major: MajorFit
    competencies: dict[str, int] = field(default_factory=dict)
    tool_evidence: dict[str, str] = field(default_factory=dict)  # tool -> sumber bukti


# ---------------------------------------------------------------- tools


def tool_key(name: str) -> str:
    """Kunci pembanding: huruf kecil, hanya huruf dan angka."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def canonical_tool(name: str, criteria: Criteria) -> str:
    """Nama baku satu tool (Skechup -> SketchUp, Autodesk AutoCAD -> AutoCAD)."""
    key = tool_key(name)
    aliases = {**{k: v.alias for k, v in criteria.tools.items()}, **criteria.tools_lain_alias}
    for canonical, names in aliases.items():
        if key in {tool_key(a) for a in names}:
            return canonical
    for canonical in criteria.tools:  # mis. "Revit Architecture" memuat "revit"
        if tool_key(canonical) in key:
            return canonical
    return name.strip()


def normalize_tools(tools: list[str], criteria: Criteria) -> list[str]:
    """Normalisasi dan hapus duplikat, urutan pertama dipertahankan."""
    seen: dict[str, str] = {}
    for tool in tools:
        canonical = canonical_tool(tool, criteria)
        seen.setdefault(tool_key(canonical), canonical)
    return list(seen.values())


def tools_score(evidence: dict[str, str], criteria: Criteria) -> float:
    """Bobot tool x faktor bukti: pengalaman kerja 100%, hanya daftar skill 50%,
    tidak disebut 0 (PRD 5.2). Maks. 100."""
    factors = criteria.tools_faktor_bukti
    total = sum(
        rule.bobot * factors.get(evidence.get(name, ABSENT), 0.0)
        for name, rule in criteria.tools.items()
    )
    return min(total, 100.0)


# ---------------------------------------------------------------- jurusan


def major_fit(education: list[Education], criteria: Criteria) -> MajorFit:
    """Jurusan paling relevan dari semua pendidikan. Status kuliah tidak berpengaruh."""
    best = MajorFit(None, criteria.jurusan.lainnya_skor, None)
    for edu in education:
        if not edu.jurusan:
            continue
        fit = _classify_major(edu.jurusan, criteria)
        if best.kelas is None or fit.skor > best.skor:
            best = fit
    return best


def _classify_major(major: str, criteria: Criteria) -> MajorFit:
    text = major.lower()
    for kelas in ("sesuai_penuh", "terkait"):
        rule = getattr(criteria.jurusan, kelas)
        if any(keyword in text for keyword in rule.kata_kunci):
            return MajorFit(kelas, rule.skor, major)
    return MajorFit("lainnya", criteria.jurusan.lainnya_skor, major)


# ---------------------------------------------------------------- gerbang


def experience_gate(months: ExperienceMonths, criteria: Criteria) -> Gate:
    """Gerbang pengalaman design & build (PRD 5.1)."""
    rule = criteria.gerbang["pengalaman"]
    rel, part = months.relevan, months.sebagian
    if rel >= rule["lolos_min_bulan_relevan"]:
        return Gate(PASS, f"relevan {rel} bulan >= {rule['lolos_min_bulan_relevan']:.0f}")
    if rel + part >= rule["tinjau_min_bulan_relevan_plus_sebagian"]:
        return Gate(REVIEW, f"relevan {rel} bulan, relevan + sebagian {rel + part} bulan")
    return Gate(FAIL, f"relevan {rel} + sebagian {part} bulan, di bawah ambang")


def inline_parens(text: str | None) -> str | None:
    """Ganti kurung di dalam nama jurusan dengan koma, karena teks ini sendiri dipakai di
    dalam kurung: "Arsitektur (Teknik)" -> "Arsitektur, Teknik". Hanya untuk teks."""
    if text is None:
        return None
    return re.sub(r"\s*\(([^()]*)\)", r", \1", text).strip(" ,")


def major_gate(fit: MajorFit, months: ExperienceMonths, criteria: Criteria) -> Gate:
    """Gerbang jurusan, termasuk aturan kompensasi (PRD 5.1)."""
    if fit.kelas in ("sesuai_penuh", "terkait"):
        label = "sesuai" if fit.kelas == "sesuai_penuh" else "bidang terkait"
        return Gate(PASS, f"jurusan {label}: {inline_parens(fit.jurusan)}")
    if fit.kelas is None:
        return Gate(REVIEW, "jurusan tidak tertulis di CV (kasus ambigu, PRD 7)")
    minimum = criteria.gerbang["kompensasi_jurusan"]["min_bulan_relevan"]
    if months.relevan >= minimum:
        return Gate(REVIEW, f"jurusan tidak terkait, kompensasi: relevan {months.relevan} bulan")
    return Gate(FAIL, f"jurusan tidak terkait: {inline_parens(fit.jurusan)}")


# ---------------------------------------------------------------- skor


def compute_components(
    effective: float, competencies: dict[str, int], evidence: dict[str, str], fit: MajorFit,
    criteria: Criteria,
) -> dict[str, float]:  # fmt: skip
    """Nilai 0-100 tiap komponen (PRD 5.2)."""
    full = criteria.pengalaman["bulan_untuk_nilai_penuh"]
    max_comp = criteria.nilai_kompetensi_maks * len(criteria.kompetensi)
    return {
        "pengalaman": min(effective / full, 1.0) * 100,
        "kompetensi": sum(competencies.values()) / max_comp * 100,
        "tools": tools_score(evidence, criteria),
        "pendidikan": fit.skor,
    }


def weighted_total(components: dict[str, float], criteria: Criteria) -> float:
    """Skor total 0-100, dibulatkan 1 desimal."""
    total = sum(components[name] * weight / 100 for name, weight in criteria.bobot.items())
    return round(total, 1)


# Zona dekat ambang (PRD 5.3): skor dalam jarak `zona_ambang` dari ambang kategori.
LOW_ZONE, SHORTLIST_ZONE, NEAR_SHORTLIST_ZONE = "bawah", "shortlist", "hampir_shortlist"
LOW_ZONE_FLAG = "skor di dekat ambang bawah"
SHORTLIST_ZONE_FLAG = "skor di dekat ambang Shortlist"
NEAR_SHORTLIST_FLAG = "hampir Shortlist"


def threshold_zone(total: float, criteria: Criteria) -> str | None:
    """Zona skor: bawah [ambang bawah - zona, ambang bawah), shortlist [70, 70 + zona],
    hampir_shortlist [70 - zona, 70), atau None. Zona 0 = nonaktif."""
    width = criteria.zona_ambang
    if width <= 0:
        return None
    low = criteria.kategori["tidak_lolos_di_bawah_skor"]
    high = criteria.kategori["shortlist_min_skor"]
    if round(low - width, 1) <= total < low:
        return LOW_ZONE
    if high <= total <= round(high + width, 1):
        return SHORTLIST_ZONE
    if round(high - width, 1) <= total < high:
        return NEAR_SHORTLIST_ZONE
    return None


def categorize(gates: dict[str, Gate], total: float, criteria: Criteria) -> str:
    """Kategori (PRD 5.3). Skor di zona ambang bawah tanpa gerbang Gugur -> Perlu
    ditinjau, karena variasi antar-run bisa membawanya ke atas ambang."""
    statuses = [g.status for g in gates.values()]
    if FAIL in statuses:
        return REJECT
    if total < criteria.kategori["tidak_lolos_di_bawah_skor"]:
        return CAT_REVIEW if threshold_zone(total, criteria) == LOW_ZONE else REJECT
    if all(s == PASS for s in statuses) and total >= criteria.kategori["shortlist_min_skor"]:
        return SHORTLIST
    return CAT_REVIEW


def _decimal(value: float) -> str:
    """49.9 -> '49,9' (desimal Indonesia)."""
    return f"{value:g}".replace(".", ",")


def zone_flags(
    gates: dict[str, Gate], total: float, category: str, criteria: Criteria
) -> list[str]:
    """Tanda zona dekat ambang. Hanya tanda; kategori sudah ditentukan categorize().

    "hampir Shortlist" hanya bila semua gerbang Lolos, karena tanpa itu skor 70 pun
    tidak menjadi Shortlist."""
    zone = threshold_zone(total, criteria)
    note = f"({_decimal(total)}; variasi terukur ±{_decimal(criteria.zona_ambang)})"
    all_pass = all(g.status == PASS for g in gates.values())
    if zone == LOW_ZONE and category == CAT_REVIEW:
        return [f"{LOW_ZONE_FLAG} {note}"]
    if zone == SHORTLIST_ZONE and category == SHORTLIST:
        return [f"{SHORTLIST_ZONE_FLAG} {note}"]
    if zone == NEAR_SHORTLIST_ZONE and category == CAT_REVIEW and all_pass:
        return [f"{NEAR_SHORTLIST_FLAG} {note}"]
    return []


# ---------------------------------------------------------------- tanda


def build_flags(
    extraction: CvExtraction, months: ExperienceMonths, criteria: Criteria, today: date
) -> list[str]:
    """Tanda PRD 5.4 ditambah tanda tanggal proyek di luar periode kerja."""
    rules = criteria.tanda
    flags: list[str] = []
    for edu in extraction.education:
        major = inline_parens(edu.jurusan)
        if (edu.status == "perkiraan_lulus" and edu.tahun_selesai is not None
                and edu.tahun_selesai < today.year):  # fmt: skip
            # menggantikan tanda status pendidikan biasa (satu tanda per pendidikan)
            flags.append(f"{GRADUATION_PASSED}: {edu.tahun_selesai} ({major})")
        elif edu.status in UNFINISHED_STATUS:
            flags.append(f"status pendidikan: {UNFINISHED_STATUS[edu.status]} ({major})")
    if months.relevan > rules["overqualified_bulan_relevan_lebih_dari"]:
        flags.append(f"kemungkinan overqualified: relevan {months.relevan} bulan")
    claim = extraction.klaim_lama_pengalaman
    if claim is not None:
        gap = abs(claim.tahun * 12 - months.total)
        if gap > rules["selisih_klaim_lebih_dari_bulan"]:
            flags.append(
                f"klaim {claim.tahun:g} tahun pengalaman tidak sesuai riwayat kerja "
                f"({months.total} bulan, selisih {gap:.0f} bulan)"
            )
    flags.extend(project_date_flags(extraction, today))
    flags.extend(rules["selalu"])
    flags.append(
        "konfirmasi soft skill saat wawancara: " + ", ".join(rules["soft_skill_konfirmasi"])
    )
    return flags


# Konfirmasi rutin yang dimiliki semua kandidat (kriteria "selalu" + soft skill).
# Dipakai dashboard (filter) dan notifikasi (tidak ikut dikirim).
ROUTINE_FLAG_MARKERS = ("ketersediaan bergabung", "soft skill")


def is_routine_flag(text: str) -> bool:
    """True bila tanda adalah konfirmasi rutin, bukan temuan khusus kandidat."""
    lowered = text.lower()
    return any(marker in lowered for marker in ROUTINE_FLAG_MARKERS)


def project_date_flags(extraction: CvExtraction, today: date) -> list[str]:
    """Tahun di deskripsi pekerjaan yang berada di luar periode kerjanya."""
    flags: list[str] = []
    for i, exp in enumerate(extraction.experiences):
        if not exp.deskripsi or not exp.mulai:
            continue
        start = int(exp.mulai[:4])
        end = today.year if exp.selesai in (None, "present") else int(exp.selesai[:4])
        outside = sorted(
            {int(y) for y in YEAR_RE.findall(exp.deskripsi)} - set(range(start, end + 1))
        )
        if outside:
            years = ", ".join(map(str, outside))
            flags.append(
                f"tanggal proyek di luar periode kerja: pekerjaan #{i} ({exp.jabatan}, "
                f"{exp.mulai} s.d. {exp.selesai}) menyebut tahun {years}"
            )
    return flags


# ---------------------------------------------------------------- gabungan


def score_candidate(
    extraction: CvExtraction, labels: list[str], competencies: dict[str, int],
    criteria: Criteria, today: date, masked_text: str,
) -> ScoreResult:  # fmt: skip
    """Hitung semua untuk satu kandidat. `labels[i]` = label pekerjaan ke-i.
    `masked_text`: teks CV tersamar, untuk bukti pemakaian tools."""
    jobs = [
        LabeledJob(f"#{i} {e.jabatan or '-'}", labels[i], e.mulai, e.selesai)
        for i, e in enumerate(extraction.experiences)
    ]
    months = count_months(jobs, today)
    effective = months.relevan + criteria.pengalaman["faktor_sebagian"] * months.sebagian
    tools = normalize_tools(extraction.tools, criteria)
    evidence = tool_evidence(masked_text, criteria)
    fit = major_fit(extraction.education, criteria)
    gates = {
        "jurusan": major_gate(fit, months, criteria),
        "pengalaman": experience_gate(months, criteria),
    }
    components = compute_components(effective, competencies, evidence, fit, criteria)
    total = weighted_total(components, criteria)
    category = categorize(gates, total, criteria)
    reasons = build_reasons(gates, components, evidence, criteria)
    flags = build_flags(extraction, months, criteria, today) + months.notes
    flags.extend(zone_flags(gates, total, category, criteria))
    flags.extend(design_build_flags(gates["pengalaman"], months))
    flags.extend(borderline_gate_flags(jobs, gates["pengalaman"], criteria, today))
    return ScoreResult(
        months, effective, gates, components, total, category, reasons, flags, tools, fit,
        competencies, evidence,
    )  # fmt: skip


DESIGN_BUILD_FLAG = "Pengalaman design & build belum terbukti di CV"


def design_build_flags(gate: Gate, months: ExperienceMonths) -> list[str]:
    """Tanda saat gerbang pengalaman Perlu ditinjau: relevan di bawah ambang, tetapi
    relevan + sebagian memenuhi. Hanya tanda; skor dan kategori tidak berubah."""
    if gate.status != REVIEW:
        return []
    total = months.relevan + months.sebagian
    return [f"{DESIGN_BUILD_FLAG} (relevan {months.relevan} bulan, "
            f"relevan + sebagian {total} bulan)"]  # fmt: skip


BORDERLINE_FLAG = "gerbang di ambang batas"


def borderline_gate_flags(
    jobs: list[LabeledJob], gate: Gate, criteria: Criteria, today: date
) -> list[str]:
    """Tanda PRD 5.4: gerbang pengalaman Gugur, tetapi menjadi Perlu ditinjau seandainya
    SATU pekerjaan berlabel "tidak" dinilai "sebagian". Kategori tidak diubah."""
    if gate.status != FAIL:
        return []
    flags: list[str] = []
    for i, job in enumerate(jobs):
        if job.label != "tidak":
            continue
        changed = [replace(j, label="sebagian") if k == i else j for k, j in enumerate(jobs)]
        months = count_months(changed, today)
        if experience_gate(months, criteria).status == REVIEW:
            total = months.relevan + months.sebagian
            flags.append(
                f"{BORDERLINE_FLAG}: gerbang pengalaman menjadi {REVIEW} bila pekerjaan "
                f"{job.name} dinilai sebagian (relevan + sebagian {total} bulan); "
                "periksa label pekerjaan ini"
            )
    return flags


def build_reasons(
    gates: dict[str, Gate], components: dict[str, float], evidence: dict[str, str],
    criteria: Criteria,
) -> list[str]:  # fmt: skip
    """2-3 alasan utama: kedua gerbang dan komponen yang paling banyak mengurangi skor."""
    reasons = [f"gerbang {name}: {gate.status} ({gate.alasan})" for name, gate in gates.items()]
    losses = {
        name: (100 - value) * criteria.bobot[name] / 100 for name, value in components.items()
    }
    weakest = max(losses, key=lambda name: losses[name])
    if losses[weakest] > 0:
        detail = f"{components[weakest]:.0f}/100, kehilangan {losses[weakest]:.1f} poin"
        if weakest == "tools":
            for kind in (ABSENT, SKILL):
                names = [t for t in criteria.tools if evidence.get(t, ABSENT) == kind]
                if names:
                    detail += f"; {EVIDENCE_LABELS[kind]}: {', '.join(names)}"
        reasons.append(f"komponen terlemah {weakest}: {detail}")
    return reasons


# ---------------------------------------------------------------- CLI


def _main() -> None:
    """CLI: python -m screening.scoring CV.pdf ... (ekstraksi dan penilaian memakai cache)."""
    from screening.config import load_settings
    from screening.extract import GroqClient
    from screening.schema import load_criteria

    parser = argparse.ArgumentParser(description="Nilai CV terhadap lowongan.")
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--criteria", type=Path, default=Path("criteria/junior_architect.json"))
    parser.add_argument("--out", type=Path, default=Path("data/samples/_scored"))
    parser.add_argument("--force-assess", action="store_true")
    args = parser.parse_args()
    settings = load_settings()
    criteria = load_criteria(args.criteria)

    def factory() -> GroqClient:
        return GroqClient(settings.groq_api_key, settings.llm_model)

    args.out.mkdir(parents=True, exist_ok=True)
    for pdf in args.pdfs:
        _score_pdf(pdf, criteria, factory, args.out, args.force_assess)


def _score_pdf(pdf: Path, criteria: Criteria, factory, out_dir: Path, force: bool) -> None:
    """Baca, samarkan, ekstrak, nilai, dan simpan hasil satu CV."""
    from screening.assess import DEFAULT_CACHE_DIR as ASSESS_DIR
    from screening.assess import assess_with_cache
    from screening.extract import DEFAULT_CACHE_DIR as EXTRACT_DIR
    from screening.extract import extract_with_cache
    from screening.pdf_reader import read_pdf
    from screening.pii import mask_pii

    today = date.today()
    masked = mask_pii(read_pdf(pdf).text)
    extraction = extract_with_cache(masked, EXTRACT_DIR / f"{pdf.stem}.json", factory).data
    assessed = assess_with_cache(
        masked, extraction, criteria, ASSESS_DIR / f"{pdf.stem}.json", factory, force
    )
    labels = [x.label for x in assessed.labels]
    competencies = {c.id: c.nilai for c in assessed.competencies}
    result = score_candidate(extraction, labels, competencies, criteria, today,
                             masked.masked_text)  # fmt: skip
    result.flags = assessed.flags + result.flags
    out = {"cv": pdf.stem, "processed_on": today.isoformat(), **asdict(result)}
    (out_dir / f"{pdf.stem}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    source = "cache" if assessed.from_cache else "LLM"
    print(f"{pdf.name}: {result.category} {result.total} (penilaian: {source}, "
          f"{assessed.total_tokens} token)")  # fmt: skip


if __name__ == "__main__":
    _main()
