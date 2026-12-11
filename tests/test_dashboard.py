"""Test dashboard: daftar, detail, keputusan HR, kriteria, dan CSV."""

from __future__ import annotations

import csv
import io
import json
import re

import pytest
from fastapi.testclient import TestClient

from app import hr, views
from app.main import AppState, create_app
from screening.extract import LlmResponse, QuotaExceededError
from tests.login_helper import SESSION_SECRET, login
from tests.memory_repo import MemoryRepo
from tests.test_api import EXTRACTION_JSON, KEY, FakeEmbedder, make_pdf
from tests.test_assess import CV, IDS, answer

HR_USER, HR_PASSWORD = "hr-uji", "sandi-uji-rekaan"


def bad_quote_answer() -> str:
    """Penilaian dengan kutipan kompetensi yang tidak ada di CV (harus ditolak)."""
    comps = [{"id": i, "nilai": 0, "alasan": "tidak ada", "kutipan": None} for i in IDS]
    comps[0] = {"id": IDS[0], "nilai": 2, "alasan": "contoh", "kutipan": "Creating shop drawings"}
    comps[1] = {
        "id": IDS[1],
        "nilai": 2,
        "alasan": "karangan",
        "kutipan": "Membuat render 3D hotel",
    }
    return answer(kompetensi=comps)


class Client:
    """LLM palsu yang bisa diatur per pengiriman."""

    assess = staticmethod(bad_quote_answer)
    quota = False

    def complete(self, messages: list[dict[str, str]]) -> LlmResponse:
        if Client.quota:
            raise QuotaExceededError("kuota habis", retry_after=10)
        is_assess = "pekerjaan" in messages[-1]["content"]
        return LlmResponse(Client.assess() if is_assess else EXTRACTION_JSON, "palsu", 1, 1)


@pytest.fixture
def app_client():
    repo = MemoryRepo()
    Client.quota = False
    state = AppState(repo, KEY, lambda deadline: Client(), FakeEmbedder(), pipeline_timeout=60,
                     dashboard_user=HR_USER, dashboard_password=HR_PASSWORD,
                     session_secret=SESSION_SECRET)  # fmt: skip
    with TestClient(create_app(state)) as client:
        login(client, HR_USER, HR_PASSWORD)
        ok = client.post("/ingest", headers={"X-API-Key": KEY},
                         data={"lowongan_id": "junior_architect", "sumber": "form"},
                         files={"file": ("cv.pdf", make_pdf(CV))})  # fmt: skip
        assert ok.status_code == 202, ok.text
        broken = client.post("/ingest", headers={"X-API-Key": KEY},
                             data={"lowongan_id": "junior_architect", "sumber": "folder"},
                             files={"file": ("cv2.pdf", b"%PDF-1.4 rusak")})  # fmt: skip
        assert broken.status_code == 202  # rusak baru ketahuan di worker
        assert client.app.state.workers.run_until_empty() == 2
        yield client, repo


def test_index_lists_candidates_and_failed_separately(app_client) -> None:
    client, repo = app_client
    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    assert "Rina Kartika" in html and "/kandidat/1" in html
    assert "Gagal diproses" in html and "InvalidPdfError" in html
    assert "Dalam antrean" not in html  # antrean kosong: tabelnya tidak tampil
    kategori = repo.list_candidates()[0]["kategori"]
    assert kategori in html


def test_index_filters_by_category_and_flag(app_client) -> None:
    client, repo = app_client
    kategori = repo.list_candidates()[0]["kategori"]
    other = next(c for c in views.CATEGORIES if c != kategori)
    assert "/kandidat/1" in client.get("/", params={"kategori": kategori}).text
    assert "/kandidat/1" not in client.get("/", params={"kategori": other}).text
    assert "/kandidat/1" not in client.get("/", params={"tanda": "ambang"}).text


def test_detail_shows_sections_contacts_and_rejected_quote(app_client) -> None:
    client, _ = app_client
    page = client.get("/kandidat/1")
    assert page.status_code == 200
    html = page.text
    assert "rina@gmail.com" in html  # kontak asli untuk HR
    for section in ("Syarat wajib", "Rincian skor", "Pengalaman kerja", "Kompetensi",
                    "Perlu dikonfirmasi saat wawancara", "Alasan kategori", "Informasi saja",
                    "Keputusan HR", "Ringkasan cepat"):  # fmt: skip
        assert section in html
    assert "Bukti tidak ditemukan di CV, nilai menjadi 0" in html
    assert "Membuat render 3D hotel" in html
    assert "Site Architect" in html and "supervising construction" in html
    assert client.get("/kandidat/99").status_code == 404


def test_decision_requires_reason_and_reviewer(app_client) -> None:
    client, repo = app_client
    empty = client.post("/kandidat/1/keputusan",
                        data={"tindakan": "tunda", "oleh": "Sari", "alasan": "   "})  # fmt: skip
    assert empty.status_code == 422 and "Alasan wajib diisi" in empty.text
    no_choice = client.post("/kandidat/1/keputusan", data={"oleh": "Sari", "alasan": "x"})
    assert no_choice.status_code == 422 and "Pilih keputusan" in no_choice.text
    legacy = {"keputusan": "setuju", "oleh": "Sari", "alasan": "x"}  # kode lama bukan pilihan
    assert client.post("/kandidat/1/keputusan", data=legacy).status_code == 422
    assert repo.decisions == []


def test_decision_is_saved_without_changing_system_score(app_client) -> None:
    client, repo = app_client
    before = repo.list_candidates()[0]
    response = client.post(
        "/kandidat/1/keputusan",
        data={"tindakan": "wawancara", "oleh": "Sari", "alasan": "Portofolio kuat"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    [saved] = repo.decisions
    assert saved["kategori_baru"] == "Shortlist" and saved["oleh"] == "Sari"
    after = repo.list_candidates()[0]
    assert (after["total"], after["kategori"]) == (before["total"], before["kategori"])
    html = client.get("/kandidat/1").text
    assert "Portofolio kuat" in html and "<strong>Lanjut ke wawancara</strong>" in html


def test_csv_has_decision_and_name_but_no_contacts(app_client) -> None:
    client, _ = app_client
    body = {"tindakan": "tidak_lanjut", "oleh": "Sari", "alasan": "Tidak cocok"}
    client.post("/kandidat/1/keputusan", data=body)
    response = client.get("/ekspor.csv")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/csv")
    text = response.content.decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 1  # kandidat gagal tidak diekspor
    row = rows[0]
    assert row["nama"] == "Rina Kartika" and row["keputusan_hr"] == "tolak"
    assert row["kategori_akhir"] == "Tidak lolos" and row["alasan_hr"] == "Tidak cocok"
    assert "rina@gmail.com" not in text and "@" not in text


def test_criteria_page_is_read_only(app_client) -> None:
    client, _ = app_client
    page = client.get("/kriteria")
    assert page.status_code == 200
    for text in ("Junior Architect", "SMK Teknik Gambar Bangunan", "status pernikahan", "45%",
                 "skor &lt; 47,5", "Skor mendekati batas (±2,5)"):  # fmt: skip
        assert text in page.text
    forms = re.findall(r"<form[^>]*>", page.text)
    assert all('action="/logout"' in f for f in forms)  # hanya logout di navbar
    assert client.post("/kriteria").status_code == 405


def test_flag_kind_and_sorting() -> None:
    ambang = "gerbang di ambang batas: gerbang pengalaman menjadi Perlu ditinjau bila ..."
    assert views.flag_kind(ambang) == "ambang"
    assert views.flag_kind("kutipan label pekerjaan #1 tidak ditemukan di CV") == "kutipan"
    assert views.flag_kind("skor di dekat ambang bawah (49,9; variasi terukur ±2,5)") == "zona_skor"
    assert views.flag_kind("hampir Shortlist (68; variasi terukur ±2,5)") == "zona_skor"
    assert views.special_flags([ambang, "konfirmasi soft skill saat wawancara: x"]) == [ambang]
    rows = [
        {"id": i, "status": "selesai", "total": t, "kategori": "Shortlist", "tanda": [],
         "diterima_pada": "2026-12-10T01:00:00+00:00", "nama": None}
        for i, t in ((1, 50.0), (2, 90.0))
    ]  # fmt: skip
    assert [r["id"] for r in views.candidate_rows(rows)[0]] == [2, 1]
    assert [r["id"] for r in views.candidate_rows(rows, urut="skor_naik")[0]] == [1, 2]
    assert json.dumps(views.to_wib("2026-12-10T01:00:00+00:00")) == '"10-12-2026 08:00"'


@pytest.mark.parametrize(
    ("raw", "pretty"),
    [("WULAN", "Wulan"), ("HENDRA RIZKI", "Hendra Rizki"), ("rudi  pratama", "Rudi  Pratama"),
     ("SITI AL-FARABI", "Siti Al-Farabi"), ("Yoga", "Yoga")],
)  # fmt: skip
def test_pretty_name(raw: str, pretty: str) -> None:
    assert views.pretty_name(raw) == pretty


def test_name_capitalized_in_page_and_csv_but_not_in_storage(app_client) -> None:
    client, repo = app_client
    repo.rows[1]["pribadi.data_pribadi"]["nama"] = ["RINA KARTIKA"]
    assert "Rina Kartika" in client.get("/").text
    detail = client.get("/kandidat/1").text
    assert "Rina Kartika" in detail and "RINA KARTIKA" not in detail
    csv_text = client.get("/ekspor.csv").content.decode("utf-8-sig")
    assert "Rina Kartika" in csv_text and "RINA" not in csv_text
    assert repo.rows[1]["pribadi.data_pribadi"]["nama"] == ["RINA KARTIKA"]


def test_list_shows_rank_by_display_order_not_id() -> None:
    rows = [
        {"id": i, "status": "selesai", "total": t, "kategori": "Shortlist", "tanda": [],
         "diterima_pada": "2026-12-10T01:00:00+00:00", "nama": None}
        for i, t in ((7, 50.0), (9, 90.0), (3, 70.0))
    ]  # fmt: skip
    ranked, _ = views.candidate_rows(rows)
    assert [(r["peringkat"], r["id"]) for r in ranked] == [(1, 9), (2, 3), (3, 7)]
    ascending, _ = views.candidate_rows(rows, urut="skor_naik")
    assert [(r["peringkat"], r["id"]) for r in ascending] == [(1, 7), (2, 3), (3, 9)]


def test_index_rank_column_and_id_on_detail(app_client) -> None:
    client, _ = app_client
    html = client.get("/").text
    assert ">No.</th>" in html and '<td class="num">1</td>' in html
    assert "ID kandidat 1" in client.get("/kandidat/1").text


# ---------------------------------------------------------------- login (Basic Auth)

PROTECTED = ["/", "/kandidat/1", "/kriteria", "/ekspor.csv", "/audit"]


@pytest.mark.parametrize("path", PROTECTED)
def test_dashboard_requires_login(app_client, path: str) -> None:
    client, _ = app_client
    anonymous = TestClient(client.app)  # tanpa login sama sekali
    response = anonymous.get(path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?next=")
    forged = TestClient(client.app, cookies={"cvs_sesi": "palsu.tandatangan"})
    assert forged.get(path, follow_redirects=False).status_code == 303
    assert client.get(path).status_code == 200


def test_post_decision_requires_login(app_client) -> None:
    client, repo = app_client
    body = {"tindakan": "tunda", "oleh": "Rani", "alasan": "cocok"}
    response = TestClient(client.app).post("/kandidat/1/keputusan", data=body,
                                           follow_redirects=False)  # fmt: skip
    assert response.status_code == 303 and response.headers["location"].startswith("/login")
    assert not [d for d in repo.decisions if d["kandidat_id"] == 1]


def test_health_open_and_ingest_uses_api_key_not_login(app_client) -> None:
    client, _ = app_client
    anonymous = TestClient(client.app)
    Client.quota = False
    assert anonymous.get("/health").status_code == 200
    assert anonymous.post("/ingest", data={"lowongan_id": "x", "sumber": "form"},
                          files={"file": ("a.pdf", b"x")}).status_code == 401  # fmt: skip
    response = anonymous.post("/ingest", headers={"X-API-Key": KEY},
                              data={"lowongan_id": "junior_architect", "sumber": "form"},
                              files={"file": ("cv.pdf", make_pdf(CV))})  # fmt: skip
    assert response.status_code == 202  # cukup API key, tanpa Basic Auth


@pytest.mark.parametrize(("user", "password", "secret"), [
    ("", "", SESSION_SECRET), ("hr", "", SESSION_SECRET), ("", "sandi", SESSION_SECRET),
    ("hr", "sandi", ""),
])  # fmt: skip
def test_dashboard_503_when_login_not_configured(user: str, password: str, secret: str) -> None:
    state = AppState(MemoryRepo(), KEY, lambda d: None, None, 60,
                     dashboard_user=user, dashboard_password=password,
                     session_secret=secret)  # fmt: skip
    with TestClient(create_app(state)) as client:
        for path in [*PROTECTED, "/login"]:
            response = client.get(path)
            assert response.status_code == 503 and "login belum dikonfigurasi" in response.text
        assert client.post("/login", data={"username": "hr"}).status_code == 503
        assert client.get("/health").status_code == 200


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "http://evil.test"}, {"Referer": "http://evil.test/form"}, {"Origin": "null"}],
)
def test_cross_site_post_rejected(app_client, headers: dict) -> None:
    client, _ = app_client
    body = {"tindakan": "tunda", "oleh": "Rani", "alasan": "cocok"}
    assert client.post("/kandidat/1/keputusan", data=body, headers=headers).status_code == 403


def test_same_origin_post_allowed(app_client) -> None:
    client, _ = app_client
    body = {"tindakan": "tunda", "oleh": "Rani", "alasan": "cocok"}
    headers = {"Origin": "http://testserver", "Referer": "http://testserver/kandidat/1"}
    response = client.post("/kandidat/1/keputusan", data=body, headers=headers,
                           follow_redirects=False)  # fmt: skip
    assert response.status_code == 303


def test_password_compared_in_constant_time() -> None:
    import inspect

    from app import auth

    source = inspect.getsource(auth)
    assert "secrets.compare_digest" in source and "user_ok & password_ok" in source


def test_detail_and_csv_show_interview_questions(app_client) -> None:
    client, _ = app_client
    html = client.get("/kandidat/1").text
    assert "<h2>Perlu dikonfirmasi saat wawancara</h2>" in html
    assert "kapan bisa mulai bergabung" in html  # konfirmasi rutin: satu baris kecil
    rows = list(csv.DictReader(io.StringIO(client.get("/ekspor.csv").text.lstrip("﻿"))))
    assert "Kapan Anda bisa mulai bergabung" in rows[0]["pertanyaan_wawancara"]


def test_detail_shows_tool_evidence_per_tool(app_client) -> None:
    client, repo = app_client
    html = client.get("/kandidat/1").text
    assert "versi penilaian v2" in html.split('id="detail-teknis"')[1]
    evidence = repo.rows[1]["skor"]["bukti_tools"]
    assert set(evidence) == {"AutoCAD", "SketchUp", "Revit"}
    tools_card = html.split("<h2>Tools</h2>")[1].split("</section>")[0]
    for kind in set(evidence.values()):
        assert f'<span class="tag">{hr.TOOL_STATUS[kind]}</span>' in tools_card
    assert "Bobot" not in tools_card  # tanpa angka
    assert views.tool_rows({}, repo.get_candidate(1)["kriteria"]) == []  # skor v1


def test_list_summary_counts_all_candidates() -> None:
    rows = [{"status": "selesai", "kategori": c} for c in
            ("Shortlist", "Perlu ditinjau", "Perlu ditinjau", "Tidak lolos")]  # fmt: skip
    rows += [{"status": "antre"}, {"status": "sedang diproses"}, {"status": "gagal"}]
    assert views.list_summary(rows) == {"total": 4, "Shortlist": 1, "Perlu ditinjau": 2,
                                        "Tidak lolos": 1, "proses": 2}  # fmt: skip


def test_navbar_and_list_toolbar(app_client) -> None:
    client, _ = app_client
    html = client.get("/").text
    nav = html.split('<nav class="navbar-links"')[1].split("</header>")[0]
    assert ">Kandidat<" in nav and ">Kriteria<" in nav and ">Audit<" in nav
    assert "ekspor.csv" not in nav and HR_USER in nav and 'action="/logout"' in nav
    assert 'class="summary"' in html and 'id="cari"' in html and 'for="cari"' in html
    assert 'data-href="/kandidat/1"' in html and "style=" not in html


def test_search_and_filtered_export(app_client) -> None:
    client, _ = app_client
    assert "/kandidat/1" in client.get("/?cari=rina").text
    miss = client.get("/?cari=tidak-ada")
    assert "/kandidat/1" not in miss.text and "cocok dengan filter" in miss.text
    assert (
        'href="/ekspor.csv?lowongan=&amp;kategori=&amp;tanda=&amp;urut=skor_turun&amp;cari=tidak-ada&amp;tab=perlu"'
        in miss.text
    )
    assert len(client.get("/ekspor.csv?cari=tidak-ada").text.strip().splitlines()) == 1
    assert "Rina" in client.get("/ekspor.csv?cari=rina").text
    other = next(c for c in views.CATEGORIES if c not in client.get("/ekspor.csv").text)
    assert len(client.get(f"/ekspor.csv?kategori={other}").text.strip().splitlines()) == 1


def test_detail_layout_order_and_danger_zone(app_client) -> None:
    client, _ = app_client
    html = client.get("/kandidat/1").text
    assert '<ol class="breadcrumb">' in html and 'href="/">Kembali ke daftar<' in html
    assert 'href="#keputusan">Beri keputusan<' in html
    main = html.split('class="col-main"')[1].split('class="col-side"')[0]
    side = html.split('class="col-side"')[1].split('id="keputusan"')[0]
    order = ["Alasan kategori", "Perlu dikonfirmasi saat wawancara", "Pengalaman kerja",
             "Kompetensi", "Tools", "Pendidikan"]  # fmt: skip
    positions = [main.index(f"<h2>{h}</h2>") for h in order]
    assert positions == sorted(positions)
    side_order = ["Syarat wajib", "Rincian skor", "Data pribadi", "Riwayat keputusan HR"]
    side_positions = [side.index(f"<h2>{h}</h2>") for h in side_order]
    assert side_positions == sorted(side_positions)
    danger = html.split('<details class="danger-zone" id="hapus"')[1]
    assert danger.startswith(" >") and 'name="konfirmasi_id"' in danger  # tertutup
    assert html.index('id="ringkasan-cepat"') < html.index('class="layout-detail"')
    assert html.index('id="keputusan"') < html.index('<details class="tech" id="detail-teknis">')
    assert html.index('id="detail-teknis"') < html.index('class="danger-zone"')
    assert "style=" not in html and "<script>" not in html
    for field in ("keputusan-pilih", "oleh", "alasan", "konfirmasi_id",
                  "hapus-oleh", "hapus-alasan"):  # fmt: skip
        assert f'for="{field}"' in html and f'id="{field}"' in html


def test_detail_danger_zone_open_on_error(app_client) -> None:
    client, _ = app_client
    body = {"konfirmasi_id": "9", "oleh": "Rani", "alasan": "permintaan kandidat"}
    html = client.post("/kandidat/1/hapus", data=body).text
    assert '<details class="danger-zone" id="hapus" open>' in html


def test_education_rows_without_institution() -> None:
    rows = views.education_rows({"data": {"education": [
        {"jenjang": "S1", "jurusan": "Arsitektur", "institusi": "Institut Rekaan",
         "tahun_mulai": 2018, "tahun_selesai": 2022, "status": "lulus"},
        {"jenjang": None, "jurusan": None, "institusi": None, "tahun_mulai": None,
         "tahun_selesai": None, "status": "tidak_diketahui"},
    ]}})  # fmt: skip
    assert rows == [
        {"jenjang": "S1", "jurusan": "Arsitektur", "tahun": "2018 – 2022", "status": "Lulus"},
        {"jenjang": "-", "jurusan": "-", "tahun": "-", "status": ""},  # disembunyikan
    ]


def test_criteria_page_header_cards_and_reasons(app_client) -> None:
    client, repo = app_client
    html = client.get("/kriteria").text
    vacancy = views.criteria_view(repo.list_vacancies()[0])
    assert f"Versi kriteria <code>{vacancy['versi']}</code>" in html and "Hanya baca" in html
    order = ["Syarat wajib", "Bobot skor", "Kategori", "Tools", "Kompetensi",
             "Pendidikan dan bidang terkait", "Atribut yang tidak dinilai"]  # fmt: skip
    positions = [html.index(f"<h2>{h}</h2>") for h in order]
    assert positions == sorted(positions)
    assert 'class="weight-bar w-45"' in html and "Cara menilai" in html
    assert "Skor mendekati batas (±2,5)" in html
    for attribute, reason in vacancy["atribut"]:
        assert f"<td>{attribute}</td><td>{reason}</td>" in html
    assert all(reason != views.DEFAULT_REASON for _, reason in vacancy["atribut"])
    assert "style=" not in html


@pytest.mark.parametrize("path", ["/", "/kandidat/1", "/kandidat/2", "/kriteria", "/audit"])
def test_pages_use_shared_stylesheet_without_inline_style(app_client, path: str) -> None:
    client, _ = app_client
    html = client.get(path).text
    assert '<link rel="stylesheet" href="/static/app.css">' in html
    assert "style=" not in html and "<style" not in html and "<script>" not in html
    assert "badge" not in html
    login_page = TestClient(client.app).get("/login").text
    assert 'href="/static/app.css"' in login_page and "style=" not in login_page
    assert 'for="username"' in login_page and 'for="password"' in login_page
    assert client.get("/static/app.css").status_code == 200


def test_detail_education_read_from_stored_extraction(app_client) -> None:
    client, repo = app_client
    stored = repo.get_candidate(1)["ekstraksi"]
    stored["data"]["education"] = [{"jenjang": "S1", "jurusan": "Arsitektur Rekaan",
                                    "institusi": "Kampus Rekaan", "tahun_mulai": 2015,
                                    "tahun_selesai": 2019, "status": "lulus"}]  # fmt: skip
    rows = views.detail_view({**repo.get_candidate(1), "ekstraksi": stored})["pendidikan"]
    assert rows[0]["jurusan"] == "Arsitektur Rekaan" and "institusi" not in rows[0]


def test_tabs_need_action_default_and_decided(app_client) -> None:
    client, _ = app_client
    html = client.get("/").text
    assert 'aria-current="page">Belum diputuskan (1)<' in html and "/kandidat/1" in html
    body = {"tindakan": "tunda", "oleh": "Rani", "alasan": "cocok"}
    client.post("/kandidat/1/keputusan", data=body)
    need = client.get("/").text
    assert 'data-href="/kandidat/1"' not in need and "Semua kandidat sudah diputuskan" in need
    assert 'data-href="/kandidat/1"' in client.get("/?tab=sudah").text
    assert 'data-href="/kandidat/1"' in client.get("/?tab=semua").text
    assert "Sudah diputuskan (1)" in need and "Semua (1)" in need
    exported = client.get("/ekspor.csv?tab=perlu").text.strip().splitlines()
    assert len(exported) == 1  # ekspor mengikuti tab aktif


def test_list_shows_top_concern_text_without_footnote(app_client) -> None:
    client, repo = app_client
    html = client.get("/").text
    row = html.split('data-href="/kandidat/1"')[1].split("</tr>")[0]
    expected = hr.top_concern(repo.rows[1]["skor"]["tanda"])
    assert (expected["judul"] or "—") in row
    assert "Tanda*" not in html and "Tanpa konfirmasi rutin" not in html
    assert "summary-item is-" not in html and "summary-value is-shortlist" in html


def test_next_in_queue_follows_need_action_order() -> None:
    rows = [{"id": i, "status": "selesai", "total": t, "keputusan": d}
            for i, t, d in [(1, 80, None), (2, 64, None), (3, 85, {"x": 1}), (4, 70, None),
                            (5, 40, None)]]  # fmt: skip
    rows.append({"id": 6, "status": "gagal", "total": None, "keputusan": None})
    rows[3]["keputusan"] = {"x": 1}  # kandidat 4 baru saja diputuskan
    assert views.next_in_queue(rows, 4) == 2  # urutan 1(80), 4(70), 2(64), 5(40)
    rows[4]["keputusan"] = {"x": 1}
    assert views.next_in_queue(rows, 5) == 1  # memutar ke awal
    for r in rows:
        r["keputusan"] = r["keputusan"] or {"x": 1}
    assert views.next_in_queue(rows, 1) is None


def test_save_and_continue_redirects(app_client) -> None:
    client, _ = app_client
    body = {"tindakan": "tunda", "oleh": "Rani", "alasan": "cocok", "lanjut": "1"}
    response = client.post("/kandidat/1/keputusan", data=body, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/?selesai=1"
    html = client.get("/kandidat/1").text
    assert 'name="lanjut" value="1">Simpan &amp; lanjut ke kandidat berikutnya<' in html


def test_criteria_audit_login_use_hr_text(app_client) -> None:
    client, _ = app_client
    criteria = client.get("/kriteria").text
    visible = criteria.split('<details class="tech">')[0]
    for technical in ("gerbang", "Gerbang", "relevan<", "sebagian", "zona", "PRD", "JSON"):
        assert technical not in visible
    assert '<details class="tech">' in criteria and "bulan efektif" in criteria
    audit = client.get("/audit").text
    assert "Per bahasa CV" in audit and "PRD" not in audit
    assert re.search(r'<td class="num">\d+%</td>', audit) and not re.search(r"\d\.\d%", audit)
    login = TestClient(client.app).get("/login").text
    assert "Masuk untuk meninjau hasil seleksi CV." in login and 'class="page-center"' in login


def test_recruiter_actions_map_to_final_category_and_old_codes() -> None:
    system = "Perlu ditinjau"
    assert views.stored_decision("wawancara", system) == ("ubah_kategori", "Shortlist")
    assert views.stored_decision("tidak_lanjut", system) == ("tolak", None)
    assert views.stored_decision("tunda", system) == ("setuju", None)
    assert views.stored_decision("wawancara", "Shortlist") == ("setuju", None)
    old = [({"keputusan": "setuju", "kategori_baru": None}, "Lanjut ke wawancara"),
           ({"keputusan": "tolak", "kategori_baru": None}, "Tidak dilanjutkan"),
           ({"keputusan": "ubah_kategori", "kategori_baru": "Perlu ditinjau"},
            "Tunda, perlu info tambahan")]  # fmt: skip
    for decision, label in old:  # data lama tetap terbaca
        assert views.decision_text(decision, "Shortlist") == label


def test_decision_form_has_no_default_and_remembers_reviewer(app_client) -> None:
    client, repo = app_client
    form = client.get("/kandidat/1").text.split('id="keputusan"')[1]
    assert '<option value="" selected>Pilih keputusan</option>' in form
    assert 'id="oleh" name="oleh" value=""' in form
    body = {"tindakan": "tunda", "oleh": "Sari Wulan", "alasan": "cek ijazah"}
    saved = client.post("/kandidat/1/keputusan", data=body, follow_redirects=False)
    assert saved.status_code == 303 and repo.decisions[-1]["keputusan"] == "setuju"
    form = client.get("/kandidat/1").text.split('id="keputusan"')[1]
    assert 'id="oleh" name="oleh" value="Sari Wulan"' in form
    assert 'name="tindakan" required>\n            <option value="" selected>' in form
    assert "Tunda, perlu info tambahan" in client.get("/?tab=semua").text
    login(client, HR_USER, HR_PASSWORD)  # sesi baru: nama peninjau tidak terbawa
    assert 'value="Sari Wulan"' not in client.get("/kandidat/1").text


def test_original_cv_behind_login_from_storage(app_client) -> None:
    client, repo = app_client
    detail = client.get("/kandidat/1").text
    assert 'href="/kandidat/1/cv"' in detail and "Lihat CV asli" in detail
    response = client.get("/kandidat/1/cv")
    assert response.status_code == 200 and response.content == repo.originals[1]
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert 'filename="cv-kandidat-1.pdf"' in response.headers["content-disposition"]
    anonymous = TestClient(client.app).get("/kandidat/1/cv", follow_redirects=False)
    assert anonymous.status_code in (302, 303, 307) and b"%PDF" not in anonymous.content
    assert client.get("/kandidat/1/cv?path=../../.env").content == repo.originals[1]
    assert client.get("/kandidat/99/cv").status_code == 404


def test_original_cv_deleted_with_candidate(app_client) -> None:
    client, repo = app_client
    data = {"konfirmasi_id": "1", "oleh": "Sari", "alasan": "permintaan kandidat"}
    assert client.post("/kandidat/1/hapus", data=data, follow_redirects=False).status_code == 303
    assert 1 not in repo.originals and client.get("/kandidat/1/cv").status_code == 404


def test_education_still_studying_shows_start_year_until_now() -> None:
    rows = views.education_rows({"data": {"education": [
        {"jenjang": "S1", "jurusan": "Arsitektur", "tahun_mulai": 2023, "tahun_selesai": None,
         "status": "masih_kuliah"},
        {"jenjang": "S1", "jurusan": "Arsitektur", "tahun_mulai": None, "tahun_selesai": 2027,
         "status": "masih_kuliah"},  # tidak jelas tahun apa: tampil apa adanya
    ]}})  # fmt: skip
    assert [r["tahun"] for r in rows] == ["2023 – sekarang", "2027"]


def test_list_labels_vacancy_filter_and_audit_groups(app_client) -> None:
    client, _ = app_client
    html = client.get("/").text
    assert "Belum diputuskan (" in html and "Perlu tindakan" not in html
    assert "Total diproses" in html and "Total selesai" not in html
    assert '<select id="lowongan" name="lowongan">' in html
    assert '<option value="junior_architect" >Junior Architect</option>' in html
    assert "<td>Form</td>" in html and "<td>form</td>" not in html
    assert 'href="/kandidat/1"' in client.get("/?tab=semua&lowongan=junior_architect").text
    rows = [
        {
            "id": 1,
            "status": "selesai",
            "total": 80.0,
            "kategori": "Shortlist",
            "tanda": [],
            "lowongan_id": "junior_architect",
            "diterima_pada": "2026-12-10",
        }
    ]
    assert views.candidate_rows(rows, lowongan="lowongan_lain")[0] == []
    audit = client.get("/audit").text
    assert "Konfirmasi rutin" not in audit and "<td>Form</td>" in audit
    assert "<td>PDF</td>" in audit and "<td>pdf</td>" not in audit


def test_education_table_major_format_matches_profile() -> None:
    rows = views.education_rows({"data": {"education": [
        {"jenjang": "S1", "jurusan": "Arsitektur (Teknik)", "tahun_mulai": None,
         "tahun_selesai": 2023, "status": "perkiraan_lulus"}]}})  # fmt: skip
    assert rows[0]["jurusan"] == "Arsitektur, Teknik"
