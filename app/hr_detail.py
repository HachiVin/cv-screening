"""Halaman detail dalam bahasa HR: ringkasan cepat, alasan kategori, dan hal yang perlu
dikonfirmasi saat wawancara. Semua dari TEMPLATE oleh kode (tanpa LLM); skor, kategori,
dan tanda tidak berubah, hanya ditulis ulang untuk HR.
"""

from __future__ import annotations

import re

from app.hr import (
    GATE_NAMES,
    GATE_STATUS,
    TITLES,
    concern_kind,
    fmt_num,
    fmt_score,
    grouped_flags,
    job_title,
    join_id,
    period_text,
)
from screening.interview import (
    Context,
    JobRef,
    ask_graduation_passed,
    ask_threshold_zone,
    jobs_from_stored,
)
from screening.scoring import (
    CAT_REVIEW,
    FAIL,
    PASS,
    REJECT,
    REVIEW,
    SHORTLIST,
    inline_parens,
    is_routine_flag,
)
from screening.tool_evidence import EXPERIENCE

# ---------------------------------------------------------------- perlu dikonfirmasi


class Facts:
    """Data kandidat yang dipakai template HR."""

    def __init__(self, detail: dict, criteria) -> None:
        skor = detail["skor"]
        self.skor, self.criteria = skor, criteria
        self.jobs: list[JobRef] = jobs_from_stored(detail["ekstraksi"], detail["penilaian"])
        names = {k.id: k.nama for k in criteria.kompetensi}
        values = {c["id"]: c["nilai"] for c in detail["penilaian"]["kompetensi"]}
        self.ctx = Context(self.jobs, names, values)
        self.rel = skor["bulan"]["relevan"]
        self.design = skor["bulan"]["relevan"] + skor["bulan"]["sebagian"]
        self.required = criteria.gerbang["pengalaman"]["lolos_min_bulan_relevan"]

    def job(self, flag: str) -> JobRef | None:
        match = re.search(r"#(\d+)", flag)
        index = int(match.group(1)) if match else -1
        return self.jobs[index] if 0 <= index < len(self.jobs) else None

    def jobs_of(self, flags: list[str]) -> list[JobRef]:
        found = [self.job(f) for f in flags]
        return list(dict.fromkeys(j for j in found if j))

    @staticmethod
    def titles(jobs: list[JobRef]) -> str:
        return join_id([job_title(j.jabatan) for j in jobs]) or "pekerjaan ini"

    @staticmethod
    def places(jobs: list[JobRef]) -> str:
        """'Interior Designer (Perusahaan A) dan Drafter (Perusahaan B)'."""
        parts = [job_title(j.jabatan) + (f" ({j.perusahaan})" if j.perusahaan else "")
                 for j in jobs]  # fmt: skip
        return join_id(parts) or "pekerjaan ini"


def _card(kind: str, text: str, question: str = "") -> dict:
    return {"jenis": kind, "judul": TITLES[kind], "teks": text, "pertanyaan": question}


def _job_cards(kind: str, flags: list[str], f: Facts) -> dict | None:
    """Hal yang menunjuk pekerjaan: semua pekerjaan digabung dalam SATU pertanyaan."""
    jobs = f.jobs_of(flags)
    titles, places = f.titles(jobs), f.places(jobs)
    if kind == "ambang":
        return _card(kind, f"Bila pekerjaan {titles} dinilai desain saja, syarat pengalaman "
                     "menjadi Perlu ditinjau.", f"Di posisi {places}, apa saja pekerjaan desain "
                     "atau pembangunan yang Anda tangani? Sebutkan satu proyek dan "
                     "peran Anda.")  # fmt: skip
    if kind in ("jabatan_saja", "kutipan_pekerjaan"):
        text = (f"Tugas di {titles} tidak dijelaskan, jadi relevansinya dinilai dari nama "
                "jabatan." if kind == "jabatan_saja" else
                f"Bukti yang dikutip untuk {titles} tidak ada di teks CV.")  # fmt: skip
        return _card(kind, text, f"Di posisi {places}, apa tugas utama Anda? Ceritakan satu "
                     "proyek yang Anda tangani.")  # fmt: skip
    if kind == "tanggal_proyek":
        years = join_id(sorted({y for x in flags for y in re.findall(r"\b(?:19|20)\d{2}\b",
                                    x.split("menyebut tahun")[-1])}))  # fmt: skip
        spans = join_id([f"{job_title(j.jabatan)} ({period_text(j.mulai, j.selesai)})"
                         for j in jobs])  # fmt: skip
        return _card(kind, f"CV menyebut proyek tahun {years} di {spans or titles}, di luar "
                     "periode kerjanya.", f"Di posisi {places}, proyek itu dikerjakan kapan, "
                     "di perusahaan mana, dan apa peran Anda?")  # fmt: skip
    if kind == "periode_tahun":
        return _card(kind, f"Untuk {titles}, CV hanya mencantumkan tahun, sehingga lama kerjanya "
                     "tidak pasti.", f"Untuk posisi {places}, bulan berapa Anda mulai dan "
                     "selesai?")  # fmt: skip
    return None


def _design_build_card(f: Facts) -> dict:
    jobs = [j for j in f.jobs if j.label == "sebagian"]
    where = f"Di posisi {f.places(jobs)}, apakah" if jobs else "Apakah"
    return _card("design_build", f"Pengalaman desain & konstruksi yang tertulis {f.rel} bulan "
                 f"dari syarat {fmt_num(f.required)} bulan; sisanya pekerjaan desain saja.",
                 f"{where} Anda terlibat sampai tahap konstruksi atau pengawasan? Ceritakan "
                 "satu proyeknya.")  # fmt: skip


def _competency_quote_card(flags: list[str], f: Facts) -> dict:
    ids = [m.group(1) for x in flags if (m := re.search(r"kompetensi '([^']+)'", x))]
    names = join_id([f.ctx.competency_names.get(i, i) for i in dict.fromkeys(ids)])
    return _card("kutipan_kompetensi", f"Bukti untuk {names} tidak ada di teks CV, sehingga "
                 "nilainya 0.", f"Ceritakan contoh nyata {names.lower()} yang pernah Anda "
                 "kerjakan: di posisi dan perusahaan mana, dan apa hasilnya?")  # fmt: skip


def _other_card(kind: str, flags: list[str], f: Facts) -> dict:
    first = flags[0]
    numbers = re.findall(r"(\d+(?:[.,]\d+)?)", first)
    if kind == "klaim":
        claim = re.search(r"klaim ([\d.,]+) tahun.*\((\d+) bulan", first)
        text = (f"CV menyebut {claim.group(1)} tahun pengalaman, sedangkan riwayat kerja yang "
                f"tertulis {claim.group(2)} bulan." if claim else first)  # fmt: skip
        return _card(kind, text, "Pengalaman apa yang belum tercantum di riwayat kerja "
                     "(posisi, perusahaan, dan periode)?")  # fmt: skip
    if kind == "zona_skor":
        return _card(kind, f"Skor {fmt_score(f.skor['total'])} dekat batas kategori, sehingga "
                     "satu nilai kompetensi bisa mengubah hasil.",
                     ask_threshold_zone(first, f.ctx)[0])  # fmt: skip
    if kind == "pendidikan":
        match = re.search(r"status pendidikan: (.+?) \((.*)\)$", first)
        major = match.group(2) if match and match.group(2) != "None" else ""
        status = match.group(1) if match else "belum selesai"
        return _card(kind, f"Pendidikan {major or 'terakhir'} tertulis {status}.",
                     "Kapan perkiraan lulus, dan bagaimana jadwal kuliah bila bekerja penuh "
                     "waktu?")  # fmt: skip
    if kind == "lulus_lewat":
        match = re.search(r": (\d{4}) \((.*)\)$", first)
        year, major = (match.group(1), match.group(2)) if match else ("", "")
        major = "" if major == "None" else major
        return _card(
            kind,
            f"Pendidikan {major or 'terakhir'} tertulis perkiraan lulus "
            f"{year}; tahun itu sudah lewat.",
            ask_graduation_passed(first, f.ctx)[0],
        )
    if kind == "overqualified":
        months = numbers[0] if numbers else "?"
        return _card(kind, f"Pengalaman desain & konstruksi {months} bulan, jauh di atas "
                     "kebutuhan posisi junior.", "Apa yang membuat Anda tertarik pada posisi "
                     "ini, dan apa yang Anda harapkan dari peran junior?")  # fmt: skip
    if kind == "nama":
        return _card(kind, "Sistem tidak menemukan nama kandidat; cek nama di berkas CV asli.")
    if kind == "ocr":
        return _card(kind, "Sebagian CV dibaca dari gambar, jadi isinya bisa kurang akurat; "
                     "cek berkas CV asli.")  # fmt: skip
    return _card("lainnya", first)


def confirm_cards(flags: list[str], f: Facts) -> list[dict]:
    """Satu kartu per hal (judul, penjelasan satu kalimat, pertanyaan), urut terpenting."""
    cards = []
    for kind, group in grouped_flags(flags).items():
        if kind == "design_build":
            cards.append(_design_build_card(f))
        elif kind == "kutipan_kompetensi":
            cards.append(_competency_quote_card(group, f))
        else:
            cards.append(_job_cards(kind, group, f) or _other_card(kind, group, f))
    return cards


def routine_line(flags: list[str]) -> str:
    """Konfirmasi rutin (dimiliki semua kandidat) dalam satu baris."""
    routine = [f for f in flags if is_routine_flag(f)]
    if not routine:
        return ""
    skills = next((f.split(":", 1)[1].strip() for f in routine
                   if "soft skill" in f.lower() and ":" in f), "")  # fmt: skip
    extra = f" dan soft skill ({skills})" if skills else ""
    return f"Rutin untuk semua kandidat: tanyakan kapan bisa mulai bergabung{extra}."


# ---------------------------------------------------------------- alasan kategori


def _major(gate: dict) -> str:
    match = re.search(r": (.+)$", gate.get("alasan") or "")
    return match.group(1) if match else ""


def major_sentence(gate: dict, f: Facts) -> str:
    major, reason = _major(gate), gate.get("alasan") or ""
    if gate["status"] == PASS:
        kind = "bidang terkait" if "bidang terkait" in reason else "sesuai"
        return f"Jurusan {kind} ({major})." if major else f"Jurusan {kind}."
    if gate["status"] == REVIEW and "tidak tertulis" in reason:
        return "Jurusan tidak tertulis di CV, sehingga perlu ditinjau HR."
    if gate["status"] == REVIEW:
        minimum = fmt_num(f.criteria.gerbang["kompensasi_jurusan"]["min_bulan_relevan"])
        return (f"Jurusan tidak terkait, tetapi pengalaman desain & konstruksi {f.rel} bulan "
                f"memenuhi syarat pengganti {minimum} bulan, sehingga perlu ditinjau "
                "HR.")  # fmt: skip
    return f"Jurusan tidak terkait ({major})." if major else "Jurusan tidak terkait."


def experience_sentence(gate: dict, f: Facts) -> str:
    required = fmt_num(f.required)
    if gate["status"] == PASS:
        return f"Pengalaman desain & konstruksi {f.rel} bulan, memenuhi syarat {required} bulan."
    if gate["status"] == REVIEW:
        return (f"Pengalaman desain & konstruksi yang tertulis {f.rel} bulan dari syarat "
                f"{required} bulan, tetapi total pengalaman arsitektur {f.design} bulan, "
                "sehingga perlu ditinjau HR.")  # fmt: skip
    return (f"Pengalaman desain & konstruksi {f.rel} bulan dan total pengalaman arsitektur "
            f"{f.design} bulan, di bawah syarat {required} bulan.")  # fmt: skip


COMPONENT_HR = {"pengalaman": "pengalaman", "kompetensi": "kompetensi", "tools": "tools",
                "pendidikan": "pendidikan"}  # fmt: skip


def thresholds(f: Facts) -> tuple[float, float]:
    """Batas yang ditulis untuk HR, sama dengan halaman Kriteria: Tidak lolos bila skor
    < batas bawah dikurangi rentang skor mendekati batas (47,5), Shortlist mulai 70."""
    cat = f.criteria.kategori
    return cat["tidak_lolos_di_bawah_skor"] - f.criteria.zona_ambang, cat["shortlist_min_skor"]


def _review_count(skor: dict) -> str:
    n = sum(g["status"] == REVIEW for g in skor["gerbang"].values())
    return {0: "", 1: "satu syarat wajib"}.get(n, f"{n} syarat wajib")


def _score_position(f: Facts) -> str:
    """Satu kalimat posisi skor terhadap batas, sesuai alasan kategori yang sebenarnya."""
    skor = f.skor
    total, kind, (low, high) = fmt_score(skor["total"]), skor["kategori"], thresholds(f)
    pending = _review_count(skor)
    if kind == SHORTLIST:
        return (f"Semua syarat wajib terpenuhi dan skor {total} mencapai batas Shortlist "
                f"({fmt_num(high)}).")  # fmt: skip
    if kind == REJECT and any(g["status"] == FAIL for g in skor["gerbang"].values()):
        return f"Ada syarat wajib yang tidak terpenuhi, sehingga tidak lolos (skor {total})."
    if kind == REJECT:
        return f"Skor {total} di bawah batas Tidak lolos ({fmt_num(low)})."
    if pending and skor["total"] >= high:
        return (f"Skor {total} sudah di atas batas Shortlist ({fmt_num(high)}), tetapi "
                f"{pending} perlu ditinjau HR.")  # fmt: skip
    text = (f"Skor {total} di antara batas Tidak lolos ({fmt_num(low)}) dan Shortlist "
            f"({fmt_num(high)}).")  # fmt: skip
    if skor["total"] < low + f.criteria.zona_ambang:
        text = (f"Skor {total} mendekati batas Tidak lolos ({fmt_num(low)}), sehingga perlu "
                "ditinjau HR.")  # fmt: skip
    return text


def score_sentence(f: Facts) -> str:
    """Kesimpulan skor terhadap batas kategori, lalu bagian yang paling menurunkan skor."""
    skor = f.skor
    text = _score_position(f)
    losses = {k: (100 - v) * f.criteria.bobot[k] / 100 for k, v in skor["komponen"].items()}
    weakest = max(losses, key=lambda k: losses[k])
    if losses[weakest] > 0:
        text += (f" Bagian yang paling menurunkan skor: {COMPONENT_HR.get(weakest, weakest)} "
                 f"({fmt_num(round(skor['komponen'][weakest]))} dari 100).")  # fmt: skip
    return text


GATE_SENTENCES = {"jurusan": major_sentence, "pengalaman": experience_sentence}


def category_reason(f: Facts) -> str:
    """ "Alasan kategori" sebagai kalimat biasa."""
    gates = f.skor["gerbang"]
    parts = [GATE_SENTENCES[n](gates[n], f) for n in GATE_SENTENCES if n in gates]
    return " ".join(parts + [score_sentence(f)])


def deciding_gate(f: Facts) -> str | None:
    """Syarat wajib yang paling menentukan kategori (gugur untuk Tidak lolos, perlu
    ditinjau untuk Perlu ditinjau di bawah batas Shortlist); None = posisi skor."""
    gates, kind = f.skor["gerbang"], f.skor["kategori"]
    status = {REJECT: FAIL, CAT_REVIEW: REVIEW}.get(kind)
    if kind == CAT_REVIEW and f.skor["total"] >= thresholds(f)[1]:
        return None
    return next((n for n in GATE_SENTENCES if gates.get(n, {}).get("status") == status), None)


def _gate_phrase(name: str, f: Facts) -> str:
    """Frasa pendek satu syarat wajib; angka sama dengan major/experience_sentence."""
    gate, required = f.skor["gerbang"][name], fmt_num(f.required)
    if name == "pengalaman" and gate["status"] == REVIEW:
        state = "belum tertulis" if f.rel == 0 else "kurang"
        return f"pengalaman konstruksi {state} ({f.rel} dari {required} bulan)"
    if name == "pengalaman":
        return f"pengalaman desain & konstruksi {f.rel} bulan, di bawah syarat {required} bulan"
    if gate["status"] == REVIEW and "tidak tertulis" in (gate.get("alasan") or ""):
        return "jurusan tidak tertulis di CV"
    if gate["status"] == REVIEW:
        return f"jurusan tidak terkait, diganti pengalaman konstruksi {f.rel} bulan"
    major = _major(gate)
    return f"jurusan tidak terkait ({major})" if major else "jurusan tidak terkait"


def _score_phrase(f: Facts) -> str:
    """Frasa pendek posisi skor; batas dan kasus sama dengan _score_position."""
    skor, (low, high) = f.skor, thresholds(f)
    total, kind = fmt_score(skor["total"]), skor["kategori"]
    if kind == SHORTLIST:
        return f"semua syarat wajib terpenuhi, skor {total} (batas Shortlist {fmt_num(high)})"
    if kind == REJECT:
        return f"skor {total} di bawah batas Tidak lolos ({fmt_num(low)})"
    pending = _review_count(skor)
    if pending and skor["total"] >= high:
        return f"skor {total} tinggi, tetapi {pending} perlu ditinjau"
    if skor["total"] < low + f.criteria.zona_ambang:
        return f"skor {total} mendekati batas Tidak lolos ({fmt_num(low)})"
    return (
        f"skor {total} di antara batas Tidak lolos ({fmt_num(low)}) dan Shortlist ({fmt_num(high)})"
    )


def short_reason(f: Facts) -> str:
    """ "Kenapa <kategori>" di notifikasi: SATU frasa pendek dari data yang sama dengan
    alasan kategori di dashboard (category_reason)."""
    name = deciding_gate(f)
    return _gate_phrase(name, f) if name else _score_phrase(f)


def gate_rows(f: Facts) -> list[dict]:
    """Kartu "Syarat wajib": nama HR, status HR, satu kalimat."""
    sentence = {"jurusan": major_sentence, "pengalaman": experience_sentence}
    return [{"nama": GATE_NAMES.get(name, name.capitalize()),
             "status": GATE_STATUS.get(g["status"], g["status"]),
             "teks": sentence[name](g, f) if name in sentence else g.get("alasan", "")}
            for name, g in f.skor["gerbang"].items()]  # fmt: skip


# ---------------------------------------------------------------- ringkasan cepat


def strengths(f: Facts) -> list[str]:
    """Maks. 3 baris: pengalaman terpenuhi, kompetensi bernilai 2, tools di pekerjaan,
    jurusan sesuai."""
    lines, gates = [], f.skor["gerbang"]
    if gates.get("pengalaman", {}).get("status") == PASS:
        lines.append(f"Pengalaman desain & konstruksi {f.rel} bulan.")
    strong = [
        f.ctx.competency_names.get(k, k) for k, v in f.ctx.competency_values.items() if v == 2
    ]
    if strong:
        lines.append(f"Kompetensi kuat: {join_id(strong)}.")
    used = [t for t, kind in (f.skor.get("bukti_tools") or {}).items() if kind == EXPERIENCE]
    if used:
        lines.append(f"Memakai {join_id(used)} di pekerjaan.")
    if gates.get("jurusan", {}).get("status") == PASS:
        lines.append(major_sentence(gates["jurusan"], f))
    return lines[:3]


STRONG_SCORE = 70  # tampilan saja: skor setinggi ambang Shortlist, kategori tidak berubah
# Pokok yang dikonfirmasi per jenis (untuk saran tindakan; judul kartu tetap di hr.TITLES).
CONFIRM_TOPIC = {
    "design_build": "pengalaman konstruksi", "ambang": "label pekerjaan yang menentukan hasil",
    "klaim": "lama pengalaman", "zona_skor": "bukti kompetensi",
    "kutipan_pekerjaan": "bukti pekerjaan", "kutipan_kompetensi": "bukti kompetensi",
    "tanggal_proyek": "tahun proyek", "jabatan_saja": "tugas di tiap pekerjaan",
    "lulus_lewat": "kelulusan", "pendidikan": "status pendidikan",
    "periode_tahun": "periode kerja", "overqualified": "minat pada posisi junior",
    "nama": "nama kandidat", "ocr": "isi CV hasil pindaian",
}  # fmt: skip


def actions(f: Facts, cards: list[dict]) -> list[str]:
    """Maks. 3 baris saran tindakan sesuai kategori dan hal terpenting."""
    kind, kinds = f.skor["kategori"], [c["jenis"] for c in cards]
    borderline = next((c for c in cards if c["jenis"] == "ambang"), None)
    label_check = ""
    if borderline:
        flags = [x for x in f.skor["tanda"] if concern_kind(x) == "ambang"]
        label_check = f"Cek ulang label pekerjaan {f.titles(f.jobs_of(flags))}."
    if kind == CAT_REVIEW and f.skor["total"] >= STRONG_SCORE:
        topic = CONFIRM_TOPIC.get(kinds[0], "hal yang perlu dikonfirmasi") if kinds else (
            "syarat yang perlu ditinjau")  # fmt: skip
        return [f"Kandidat kuat. Jadwalkan telepon singkat (15 menit) untuk mengonfirmasi "
                f"{topic}."]  # fmt: skip
    if kind == REJECT and not cards:
        return ["Tidak perlu tindakan lanjutan."]
    if kind == SHORTLIST:
        diploma = "lulus_lewat" in kinds
        lines = ["Jadwalkan wawancara dan minta ijazah atau surat keterangan lulus." if diploma
                 else "Jadwalkan wawancara."]  # fmt: skip
        other = [k for k in kinds if k != "lulus_lewat"]
        if other:
            lines.append(f"Saat wawancara, konfirmasi {CONFIRM_TOPIC.get(other[0], 'hal ini')}.")
    elif kind == CAT_REVIEW:
        first = {"design_build": "Tinjau pengalaman konstruksi sebelum memutuskan.",
                 "zona_skor": "Baca bukti kompetensi sebelum memutuskan; skor mendekati batas.",
                 "pendidikan": "Pastikan status pendidikan sebelum memutuskan.",
                 "lulus_lewat": "Minta ijazah atau surat keterangan lulus sebelum memutuskan.",
                 "ambang": label_check}.get(kinds[0] if kinds else "", "")  # fmt: skip
        if f.skor["gerbang"].get("jurusan", {}).get("status") == REVIEW:
            first = first or "Cek jurusan di berkas CV asli."
        lines = [_merge_review(first)]
    else:
        lines = [f"{label_check[:-1]}: bisa mengubah syarat pengalaman."] if label_check else []
        lines.append("Bila hasil sudah sesuai, pilih Tidak dilanjutkan.")
    return lines[:3]


REVIEW_ADVICE = "hal yang perlu dikonfirmasi sebelum menghubungi kandidat."


def _merge_review(first: str) -> str:
    """Satu kalimat "Tinjau ..." (dua kalimat berawalan "Tinjau" digabung)."""
    if first.startswith("Tinjau ") and first.endswith(" sebelum memutuskan."):
        return (
            f"{first.removesuffix(' sebelum memutuskan.')} dan hal lain yang perlu "
            "dikonfirmasi sebelum menghubungi kandidat."
        )
    return " ".join(x for x in (first, f"Tinjau {REVIEW_ADVICE}") if x)


EDUCATION_RANK = {"S3": 8, "S2": 7, "S1": 6, "D4": 6, "D3": 5, "D2": 4, "D1": 3,
                  "SMK": 2, "SMA": 2, "SMU": 2}  # fmt: skip
EDUCATION_NOTE = {"masih_kuliah": "masih kuliah", "perkiraan_lulus": "perkiraan lulus"}


def _job_order(job: JobRef) -> tuple[str, str]:
    """Kunci urutan posisi terakhir: yang masih berjalan dulu, lalu tanggal terbaru."""
    end = "9999" if (job.selesai or "").lower() in ("present", "sekarang") else job.selesai
    return end or "", job.mulai or ""


def _education_parts(education: list[dict]) -> tuple[str, str]:
    """(jenjang + jurusan, status singkat) pendidikan tertinggi yang tertulis."""
    ranked = sorted(education, key=lambda e: EDUCATION_RANK.get(
        (e.get("jenjang") or "").upper(), 0), reverse=True)  # fmt: skip
    if not ranked:
        return "", ""
    top = ranked[0]
    major = inline_parens(top.get("jurusan"))  # "Arsitektur (Teknik)" -> "Arsitektur, Teknik"
    text = " ".join(x for x in (top.get("jenjang"), major) if x)
    return text, EDUCATION_NOTE.get(top.get("status") or "", "") if text else ""


def highest_education(education: list[dict]) -> str:
    """'S1 Arsitektur (masih kuliah)': jenjang tertinggi yang tertulis."""
    text, note = _education_parts(education)
    return f"{text} ({note})" if note else text


def _education_of(detail: dict) -> list[dict]:
    return (detail["ekstraksi"].get("data") or {}).get("education") or []


def last_job(f: Facts) -> JobRef | None:
    """Posisi terakhir: yang masih berjalan dulu, lalu tanggal terbaru."""
    dated = [j for j in f.jobs if j.mulai]
    return max(dated, key=_job_order) if dated else None


def profile_points(detail: dict, f: Facts) -> list[str]:
    """Profil notifikasi, maks. 3 butir pendek, dari data yang sama dengan profile_line."""
    total, design = fmt_score(f.skor["bulan"]["total"] / 12), fmt_score(f.design / 12)
    points = [f"{total} tahun pengalaman arsitektur" if total == design
              else f"{total} tahun kerja, {design} tahun di bidang arsitektur"]  # fmt: skip
    job = last_job(f)
    if job:
        points.append(f"Posisi terakhir: {job_title(job.jabatan)}")
    text, note = _education_parts(_education_of(detail))
    if text:
        points.append(f"{text}, {note}" if note else text)
    return points


def profile_line(detail: dict, f: Facts) -> str:
    """Satu baris profil: total pengalaman (tahun), posisi terakhir, pendidikan tertinggi."""
    # angka sama dengan alasan kategori: total arsitektur = desain & konstruksi + desain saja
    parts = [f"Pengalaman kerja {fmt_score(f.skor['bulan']['total'] / 12)} tahun "
             f"(relevan arsitektur {fmt_score(f.design / 12)} tahun)"]  # fmt: skip
    last = last_job(f)
    if last:
        parts.append(f"Posisi terakhir: {job_title(last.jabatan)} "
                     f"({period_text(last.mulai, last.selesai)})")  # fmt: skip
    education = highest_education(_education_of(detail))
    if education:
        parts.append(f"Pendidikan: {education}")
    return " · ".join(parts)


def quick_summary(f: Facts, cards: list[dict]) -> dict:
    return {"kekuatan": strengths(f), "konfirmasi": [c["judul"] for c in cards][:3],
            "tindakan": actions(f, cards)}  # fmt: skip


def notification_text(detail: dict) -> dict:
    """Teks notifikasi DingTalk dari data dan fungsi yang SAMA dengan halaman detail:
    profil (butir), satu frasa alasan, label "Perlu dikonfirmasi" (semua; dipotong saat
    disusun), dan saran tindakan. Tanpa pertanyaan wawancara."""
    f = Facts(detail, detail["kriteria"])
    cards = confirm_cards(f.skor["tanda"], f)
    return {"profil": profile_points(detail, f), "alasan": short_reason(f),
            "konfirmasi": [c["judul"] for c in cards],
            "pertanyaan": [c["pertanyaan"] for c in cards if c.get("pertanyaan")],
            "saran": " ".join(actions(f, cards))}  # fmt: skip


def detail_extras(detail: dict) -> dict:
    """Konteks tambahan halaman detail (semua dict/list/str supaya bisa disamarkan demo)."""
    if detail["skor"] is None:
        return {}
    f = Facts(detail, detail["kriteria"])
    cards = confirm_cards(f.skor["tanda"], f)
    return {
        "ringkasan": quick_summary(f, cards),
        "alasan_hr": category_reason(f),
        "profil": profile_line(detail, f),
        "konfirmasi": cards,
        "rutin": routine_line(f.skor["tanda"]),
        "syarat": gate_rows(f),
    }
