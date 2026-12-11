"""Logika tampilan dashboard: filter, urutan, detail, validasi keputusan HR, CSV.

Fungsi di sini murni (tanpa database) supaya mudah dites. Tidak ada yang menghitung
ulang skor atau kategori: semuanya dibaca dari hasil pipeline yang tersimpan,
kecuali bulan per pekerjaan yang dihitung ulang oleh kode dengan aturan yang sama.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import UTC, date, datetime, timedelta, timezone

from screening.experience import LabeledJob, count_months
from screening.extract import normalize, quote_in_text
from screening.interview import jobs_from_stored, suggest_questions
from screening.scoring import CAT_REVIEW, REJECT, ROUTINE_FLAG_MARKERS, SHORTLIST, inline_parens
from screening.tool_evidence import ABSENT, EVIDENCE_LABELS

WIB = timezone(timedelta(hours=7), "WIB")
CATEGORIES = (SHORTLIST, CAT_REVIEW, REJECT)
DECISION_LABELS = {"setuju": "Setujui", "tolak": "Tolak", "ubah_kategori": "Ubah kategori"}
# Pilihan keputusan dalam bahasa recruiter -> kategori akhir. Disimpan tetap dengan kode
# lama (setuju/tolak/ubah_kategori), jadi data lama dan audit tetap terbaca.
RECRUITER_ACTIONS = {
    "wawancara": ("Lanjut ke wawancara", SHORTLIST),
    "tidak_lanjut": ("Tidak dilanjutkan", REJECT),
    "tunda": ("Tunda, perlu info tambahan", CAT_REVIEW),
}
ACTION_BY_CATEGORY = {category: label for label, category in RECRUITER_ACTIONS.values()}
COMPONENT_NAMES = {
    "pengalaman": "Pengalaman", "kompetensi": "Kompetensi",
    "tools": "Tools", "pendidikan": "Pendidikan",
}  # fmt: skip

# Jenis tanda untuk filter. Urutan penting: yang pertama cocok dipakai.
FLAG_KINDS: list[tuple[str, str, tuple[str, ...]]] = [
    ("design_build", "Design & build belum terbukti", ("design & build belum terbukti",)),
    ("ambang", "Gerbang di ambang batas", ("gerbang di ambang batas",)),
    ("zona_skor", "Skor dekat ambang kategori", ("skor di dekat ambang", "hampir shortlist")),
    ("jabatan_saja", "Relevansi dari jabatan saja", ("relevansi dari jabatan saja",)),
    ("kutipan", "Kutipan tidak ditemukan", ("tidak ditemukan di cv",)),
    ("nama", "Nama tidak terdeteksi", ("nama tidak terdeteksi",)),
    ("ocr", "Dibaca lewat OCR", ("dibaca lewat ocr",)),
    ("lulus_lewat", "Perkiraan lulus sudah lewat", ("perkiraan lulus sudah lewat",)),
    ("pendidikan", "Status pendidikan", ("status pendidikan",)),
    ("overqualified", "Kemungkinan overqualified", ("overqualified",)),
    ("klaim", "Klaim pengalaman tidak sesuai", ("klaim ",)),
    ("tanggal_proyek", "Tanggal proyek di luar periode", ("tanggal proyek di luar",)),
    ("periode_tahun", "Periode hanya tahun", ("hanya tahun yang tertulis",)),
    ("rutin", "Konfirmasi rutin (semua kandidat)", ROUTINE_FLAG_MARKERS),
]
FLAG_LABELS = {key: label for key, label, _ in FLAG_KINDS} | {"lainnya": "Lainnya"}


def flag_kind(text: str) -> str:
    """Jenis tanda dari teksnya."""
    lowered = text.lower()
    for key, _, needles in FLAG_KINDS:
        if any(n in lowered for n in needles):
            return key
    return "lainnya"


def special_flags(flags: list[str]) -> list[str]:
    """Tanda selain konfirmasi rutin yang dimiliki semua kandidat."""
    return [f for f in flags if flag_kind(f) != "rutin"]


def to_wib(value: datetime | str | None) -> str:
    """Waktu dalam WIB, mis. '10-12-2026 20:02'."""
    if value is None:
        return "-"
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(WIB).strftime("%d-%m-%Y %H:%M")


_WORD_RE = re.compile(r"[^\W\d_]+")


def pretty_name(name: str) -> str:
    """Huruf awal kapital per kata, hanya untuk tampilan: 'WULAN' -> 'Wulan',
    'AL-FARABI' -> 'Al-Farabi'. Data asli di database tidak diubah."""
    return _WORD_RE.sub(lambda m: m.group(0).capitalize(), name.strip())


def display_name(names: list[str] | None) -> str:
    """Nama asli pertama yang terdeteksi, dirapikan untuk tampilan."""
    return pretty_name(names[0]) if names else "(nama tidak terdeteksi)"


def final_category(decision: dict | None, system_category: str | None) -> str | None:
    """Kategori akhir menurut keputusan HR terakhir (None bila belum diputuskan)."""
    if not decision:
        return None
    if decision["keputusan"] == "setuju":
        return system_category
    if decision["keputusan"] == "tolak":
        return REJECT
    return decision["kategori_baru"]


def decision_text(decision: dict | None, system_category: str | None) -> str:
    """Keputusan HR dalam bahasa recruiter, dari kategori akhirnya (data lama ikut)."""
    if not decision:
        return "Belum ditinjau"
    final = final_category(decision, system_category)
    return ACTION_BY_CATEGORY.get(final or "", final or "Belum ditinjau")


# ---------------------------------------------------------------- daftar


def candidate_rows(
    rows: list[dict],
    kategori: str = "",
    tanda: str = "",
    urut: str = "skor_turun",
    cari: str = "",
    tab: str = "",
    lowongan: str = "",
) -> tuple[list[dict], list[dict]]:
    """(kandidat selesai yang lolos filter, kandidat gagal/diproses).

    `cari` dicocokkan dengan nama yang tampil (dalam mode demo: label "Kandidat N",
    karena baris sudah dianonimkan sebelum sampai di sini)."""
    done, other, needle = [], [], cari.strip().casefold()
    for row in rows:
        if row["status"] != "selesai":
            available = row.get("tersedia_pada")
            other.append({**row, "nama_tampil": display_name(row.get("nama")),
                          "masuk": to_wib(row["diterima_pada"]),
                          "tersedia": to_wib(available) if available else ""})  # fmt: skip
            continue
        kinds = {flag_kind(f) for f in row["tanda"]}
        if lowongan and row.get("lowongan_id") != lowongan:
            continue
        if (kategori and row["kategori"] != kategori) or (tanda and tanda not in kinds):
            continue
        if needle and needle not in display_name(row.get("nama")).casefold():
            continue
        decided = bool(row.get("keputusan"))
        if (tab == "perlu" and decided) or (tab == "sudah" and not decided):
            continue
        done.append(_summary_row(row))
    key = {"skor_turun": lambda r: -r["total"], "skor_naik": lambda r: r["total"],
           "masuk": lambda r: r["diterima_pada"]}.get(urut, lambda r: -r["total"])  # fmt: skip
    ranked = [{**row, "peringkat": i} for i, row in enumerate(sorted(done, key=key), start=1)]
    return ranked, other


TABS = {"perlu": "Belum diputuskan", "semua": "Semua", "sudah": "Sudah diputuskan"}


def next_in_queue(rows: list[dict], current_id: int) -> int | None:
    """Kandidat berikutnya dalam urutan tab "Belum diputuskan" (skor tertinggi dulu) setelah
    kandidat yang baru diputuskan; memutar ke awal; None bila semua sudah diputuskan."""
    queue = [r for r in rows if r["status"] == "selesai"
             and (r["id"] == current_id or not r.get("keputusan"))]  # fmt: skip
    queue.sort(key=lambda r: -r["total"])
    ids = [r["id"] for r in queue]
    if current_id not in ids:
        return ids[0] if ids else None
    position = ids.index(current_id)
    rest = ids[position + 1 :] + ids[:position]
    return rest[0] if rest else None


def list_summary(rows: list[dict]) -> dict[str, int]:
    """Ringkasan di atas tabel: semua kandidat (tanpa filter)."""
    done = [r for r in rows if r["status"] == "selesai"]
    summary = {"total": len(done)} | {c: sum(r["kategori"] == c for r in done) for c in CATEGORIES}
    summary["proses"] = sum(r["status"] in ("antre", "sedang diproses") for r in rows)
    return summary


def _summary_row(row: dict) -> dict:
    return {
        **row,
        "nama_tampil": display_name(row.get("nama")),
        "masuk": to_wib(row["diterima_pada"]),
        "jumlah_tanda": len(special_flags(row["tanda"])),
        "keputusan_teks": decision_text(row.get("keputusan"), row["kategori"]),
        "kategori_akhir": final_category(row.get("keputusan"), row["kategori"]),
    }


# ---------------------------------------------------------------- detail


def detail_view(detail: dict) -> dict:
    """Semua bagian halaman detail dari data tersimpan."""
    criteria, skor = detail["kriteria"], detail["skor"]
    view = {"kandidat": detail["kandidat"], "pribadi": detail["pribadi"] or {},
            "kriteria": criteria, "skor": skor, "keputusan": detail["keputusan"]}  # fmt: skip
    if skor is None:
        return view
    last = detail["keputusan"][-1] if detail["keputusan"] else None
    view.update(
        nama=display_name((detail["pribadi"] or {}).get("nama")),
        komponen=component_rows(skor["komponen"], criteria.bobot),
        tools=tool_rows(skor.get("bukti_tools") or {}, criteria),
        pekerjaan=job_rows(detail["ekstraksi"], detail["penilaian"], skor["tanggal_proses"]),
        kompetensi=competency_rows(detail["penilaian"]["kompetensi"], criteria),
        tanda=[(f, FLAG_LABELS[flag_kind(f)]) for f in skor["tanda"]],
        pertanyaan=interview_questions(detail),
        pendidikan=education_rows(detail["ekstraksi"]),
        kategori_akhir=final_category(last, skor["kategori"]),
        keputusan_teks=decision_text(last, skor["kategori"]),
    )
    return view


_EDU_STATUS = {
    "lulus": "Lulus", "masih_kuliah": "Masih kuliah",
    "perkiraan_lulus": "Perkiraan lulus", "tidak_diketahui": "",
}  # fmt: skip


def education_rows(ekstraksi: dict) -> list[dict]:
    """Pendidikan untuk halaman detail: jenjang, jurusan, tahun, status.
    Nama institusi sengaja tidak ditampilkan: nama kampus tidak dinilai (PRD 7)."""
    rows = []
    for edu in (ekstraksi.get("data") or {}).get("education") or []:
        start, end = edu.get("tahun_mulai"), edu.get("tahun_selesai")
        years = " – ".join(str(y) for y in (start, end) if y) or "-"
        if edu.get("status") == "masih_kuliah" and start and not end:
            years = f"{start} – sekarang"  # hanya tahun mulai tertulis; tahun lain apa adanya
        rows.append({
            "jenjang": edu.get("jenjang") or "-",
            "jurusan": inline_parens(edu.get("jurusan")) or "-",  # sama dengan profil singkat
            "tahun": years, "status": _EDU_STATUS.get(edu.get("status"), "-"),
        })  # fmt: skip
    return rows


def interview_questions(detail: dict) -> list[str]:
    """Pertanyaan wawancara yang disarankan (template, tanpa LLM) untuk satu kandidat."""
    if not detail.get("skor"):
        return []
    jobs = jobs_from_stored(detail.get("ekstraksi"), detail.get("penilaian"))
    names = {k.id: k.nama for k in detail["kriteria"].kompetensi}
    values = {c["id"]: c["nilai"] for c in (detail.get("penilaian") or {}).get("kompetensi", [])}
    return [q.teks for q in suggest_questions(detail["skor"]["tanda"], jobs, names, values)]


def tool_rows(evidence: dict[str, str], criteria) -> list[dict]:
    """Per tool lowongan: bobot, sumber bukti, dan nilai (bobot x faktor). Kosong untuk v1."""
    if not evidence:
        return []
    factors = criteria.tools_faktor_bukti
    return [
        {"nama": name, "bobot": rule.bobot,
         "bukti": EVIDENCE_LABELS[evidence.get(name, ABSENT)],
         "jenis": evidence.get(name, ABSENT),
         "nilai": rule.bobot * factors.get(evidence.get(name, ABSENT), 0.0)}
        for name, rule in criteria.tools.items()
    ]  # fmt: skip


def component_rows(components: dict[str, float], weights: dict[str, float]) -> list[dict]:
    """Bobot x nilai per komponen; jumlah kontribusi = skor total."""
    return [
        {"nama": COMPONENT_NAMES.get(name, name), "bobot": weight,
         "nilai": components[name], "kontribusi": components[name] * weight / 100}
        for name, weight in weights.items()
    ]  # fmt: skip


def job_rows(ekstraksi: dict, penilaian: dict, processed_on: date | str) -> list[dict]:
    """Pekerjaan, periode, bulan, label beserta alasan, dan kemiripan embedding."""
    today = date.fromisoformat(processed_on) if isinstance(processed_on, str) else processed_on
    labels = {x["index"]: x for x in penilaian["label"]}
    sims = {x["index"]: x for x in (penilaian.get("kemiripan") or [])}
    text = normalize(ekstraksi["teks_tersamar"])
    rows = []
    for i, exp in enumerate(ekstraksi["data"]["experiences"]):
        label = labels.get(i, {})
        job = LabeledJob(f"#{i}", label.get("label", "tidak"), exp["mulai"], exp["selesai"])
        rows.append({
            "index": i, "jabatan": exp.get("jabatan") or "-", "perusahaan": exp.get("perusahaan"),
            "jenis": exp.get("jenis"),
            "periode": f"{exp['mulai'] or '?'} s.d. {exp['selesai'] or '?'}",
            "mulai": exp["mulai"], "selesai": exp["selesai"],
            "bulan": count_months([job], today).total,
            "label": label.get("label"), "alasan": label.get("alasan"),
            "kutipan": label.get("kutipan"),
            "kutipan_ok": quote_in_text(label.get("kutipan"), text),
            "kemiripan": sims.get(i),
        })  # fmt: skip
    return rows


def competency_rows(competencies: list[dict], criteria) -> list[dict]:
    """Nilai 0/1/2, kutipan, dan apakah kutipan ditolak pemeriksaan."""
    names = {k.id: k.nama for k in criteria.kompetensi}
    return [{**c, "nama": names.get(c["id"], c["id"])} for c in competencies]


# ---------------------------------------------------------------- keputusan HR


def stored_decision(action: str, system_category: str | None) -> tuple[str, str | None]:
    """Pilihan recruiter -> (kode keputusan, kategori_baru) yang disimpan."""
    final = RECRUITER_ACTIONS[action][1]
    if final == system_category:
        return "setuju", None
    if final == REJECT:
        return "tolak", None
    return "ubah_kategori", final


def validate_decision(form: dict[str, str],
                      system_category: str | None) -> tuple[dict, list[str]]:  # fmt: skip
    """Bersihkan isian keputusan HR; kembalikan (keputusan, daftar kesalahan).
    Tidak ada pilihan bawaan: HR wajib memilih salah satu tindakan."""
    action = (form.get("tindakan") or "").strip()
    decision = {"keputusan": "", "kategori_baru": None,
                "oleh": (form.get("oleh") or "").strip()[:80],
                "alasan": (form.get("alasan") or "").strip()}  # fmt: skip
    errors = []
    if action in RECRUITER_ACTIONS:
        decision["keputusan"], decision["kategori_baru"] = stored_decision(action, system_category)
    else:
        errors.append("Pilih keputusan: Lanjut ke wawancara, Tidak dilanjutkan, atau Tunda.")
    if not decision["oleh"]:
        errors.append("Nama peninjau wajib diisi.")
    if not decision["alasan"]:
        errors.append("Alasan wajib diisi.")
    return decision, errors


def validate_deletion(kandidat_id: int, form: dict[str, str]) -> tuple[dict, list[str]]:
    """Isian hapus data: ID diketik ulang, nama peninjau dan alasan wajib."""
    cleaned = {k: (form.get(k) or "").strip() for k in ("konfirmasi_id", "oleh", "alasan")}
    errors = []
    if cleaned["konfirmasi_id"] != str(kandidat_id):
        errors.append(f"ID kandidat tidak cocok. Ketik {kandidat_id} untuk konfirmasi.")
    if not cleaned["oleh"]:
        errors.append("Nama peninjau wajib diisi.")
    if not cleaned["alasan"]:
        errors.append("Alasan wajib diisi.")
    return cleaned, errors


# ---------------------------------------------------------------- CSV

CSV_COLUMNS = [
    "kandidat_id", "nama", "sumber", "diterima_wib", "skor", "kategori_sistem",
    "gerbang_jurusan", "gerbang_pengalaman", "tanda", "alasan_sistem",
    "keputusan_hr", "kategori_akhir", "peninjau", "alasan_hr", "waktu_keputusan_wib",
    "pertanyaan_wawancara",
]  # fmt: skip


def export_csv(rows: list[dict], questions: dict[int, list[str]] | None = None,
               keep_order: bool = False) -> str:  # fmt: skip
    """CSV hasil screening. Data pribadi hanya nama, tanpa kontak.
    `questions`: pertanyaan wawancara per kandidat_id. `keep_order`: pakai urutan `rows`
    (urutan tampil di dashboard), bukan skor tertinggi."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    done = [r for r in rows if r["status"] == "selesai"]
    for row in done if keep_order else sorted(done, key=lambda r: -r["total"]):
        decision = row.get("keputusan") or {}
        gates = row.get("gerbang") or {}
        writer.writerow({
            "kandidat_id": row["id"], "nama": display_name(row.get("nama")),
            "sumber": row["sumber"], "diterima_wib": to_wib(row["diterima_pada"]),
            "skor": row["total"], "kategori_sistem": row["kategori"],
            "gerbang_jurusan": gates.get("jurusan", {}).get("status"),
            "gerbang_pengalaman": gates.get("pengalaman", {}).get("status"),
            "tanda": " | ".join(row["tanda"]), "alasan_sistem": " | ".join(row.get("alasan") or []),
            "keputusan_hr": decision.get("keputusan", ""),
            "kategori_akhir": final_category(decision or None, row["kategori"]) or "",
            "peninjau": decision.get("oleh", ""), "alasan_hr": decision.get("alasan", ""),
            "waktu_keputusan_wib": to_wib(decision["dibuat_pada"]) if decision else "",
            "pertanyaan_wawancara": " | ".join((questions or {}).get(row["id"], [])),
        })  # fmt: skip
    return buffer.getvalue()


# ---------------------------------------------------------------- kriteria

# Alasan per atribut yang tidak dinilai (daftarnya dari kriteria / PRD 7; di sini
# hanya penjelasan untuk HR, daftar tidak berubah).
ATTRIBUTE_REASONS = {
    "usia/tanggal lahir": "Tidak menunjukkan kemampuan kerja; berisiko diskriminasi usia.",
    "jenis kelamin": "Atribut pribadi yang dilindungi; tidak berkaitan dengan pekerjaan.",
    "agama": "Atribut pribadi yang dilindungi; tidak berkaitan dengan pekerjaan.",
    "status pernikahan": "Atribut pribadi; tidak berkaitan dengan kemampuan kerja.",
    "foto": "Membuka bias penampilan; tidak menunjukkan kemampuan kerja.",
    "nama kampus": "Menilai prestise institusi, bukan kemampuan; yang dinilai jurusan.",
}
DEFAULT_REASON = "Tidak berkaitan dengan kemampuan kerja."


def criteria_view(vacancy: dict) -> dict:
    """Data halaman kriteria: sidik isi kriteria sebagai versi, bobot untuk batang."""
    criteria = vacancy["kriteria"]
    canonical = json.dumps(criteria.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    weights = [
        {"nama": COMPONENT_NAMES.get(k, k.capitalize()), "bobot": w,
         "kelas": f"w-{int(round(w / 5) * 5)}"}  # batang dibulatkan ke 5%; angka tetap persis
        for k, w in criteria.bobot.items()
    ]  # fmt: skip
    return {
        **vacancy,
        "versi": hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:8],
        "bobot": weights,
        "atribut": [
            (a, ATTRIBUTE_REASONS.get(a, DEFAULT_REASON)) for a in criteria.atribut_tidak_dinilai
        ],  # fmt: skip
    }
