# CV Screening Otomatis (Proof of Concept)

Seleksi awal CV lamaran secara otomatis untuk HR. CV masuk lewat form atau
folder, data pribadinya disamarkan, isinya diekstraksi LLM, lalu disaring dan
dinilai oleh **kode**. Hasilnya tampil di dashboard dan dikirim ke grup
DingTalk HR.

- Kebutuhan dan aturan penilaian: [PRD.md](PRD.md)
- Hasil pengukuran PoC: [EVALUASI.md](EVALUASI.md)
- Hasil per versi penilaian (tanpa data pribadi): `evaluasi/hasil_vN.json`,
  diekspor dengan `docker compose exec -T app python -m screening.results_export`
- Workflow n8n: [n8n/README.md](n8n/README.md)

## Masalah dan solusi

**Masalah:** HR membaca setiap CV secara manual untuk menyaring kandidat. Ini
lambat dan penilaiannya bisa tidak konsisten antar-CV (PRD 1).

**Solusi:**

- Satu pipeline untuk semua sumber CV.
- LLM hanya membaca dan mengekstraksi isi CV, serta memberi label relevansi
  pengalaman dengan kutipan bukti. Setiap kutipan dicek oleh kode, harus ada
  di teks CV.
- Gerbang, skor, ranking, dan kategori (Shortlist / Perlu ditinjau / Tidak
  lolos) dihitung oleh kode Python, tidak pernah oleh LLM.
- Kasus ambigu masuk Perlu ditinjau. Keputusan akhir tetap di tangan HR dan
  tercatat beserta alasannya.

**Fitur utama:**

- Intake lewat form dan folder (n8n), PDF dan DOCX, OCR untuk halaman PDF tanpa teks.
- Antrean tahan restart di Postgres: `/ingest` menjawab 202, worker (`WORKER_COUNT`)
  memproses di latar; kuota Groq (429) mengembalikan CV ke antrean, bukan gagal.
- Pengatur laju bersama untuk kuota Groq (`GROQ_TPM`, `GROQ_RPM`).
- Dashboard dengan login form, dalam bahasa HR: daftar, detail (profil singkat,
  alasan kategori, "Perlu dikonfirmasi", saran tindakan, kutipan bukti, pertanyaan
  wawancara), CV asli, keputusan recruiter, kriteria, audit, ekspor CSV, hapus
  data, retensi.
- Notifikasi DingTalk (markdown) dalam bahasa HR, tanpa data kontak.
- Mode demo anonim (`DEMO_ANONIM=1`) dan reset demo (`python -m screening.demo_reset`)
  untuk presentasi.
- Alat evaluasi: e2e, uji kestabilan, uji bahasa, OCR, load test (EVALUASI.md).

## Arsitektur

```mermaid
flowchart LR
    subgraph Intake
        F[Form lamaran<br/>n8n Form Trigger]
        D[Folder data/inbox/&lt;lowongan&gt;/<br/>simulasi ekspor JobStreet]
    end
    N[n8n<br/>:5679]
    A[App FastAPI<br/>/ingest, worker antrean,<br/>dashboard :8200]
    P[(PostgreSQL<br/>:5433<br/>data pribadi di skema terpisah)]
    G[Groq LLM<br/>teks sudah disamarkan]
    E[Embedding e5<br/>lokal, informasi saja]
    T[DingTalk<br/>grup HR]
    H[HR<br/>dashboard + CSV]

    F --> N
    D --> N
    N -- "POST /ingest (X-API-Key)" --> A
    N -- "POST /inbox/pindah" --> A
    A <--> G
    A <--> E
    A <--> P
    A -- notifikasi --> T
    H --> A
```

## Alur pipeline

```
Form / Folder ─► n8n ─► POST /ingest: cek API key, format, lowongan, duplikat
                        ─► simpan ke antrean Postgres ─► 202 + id kandidat
Worker (WORKER_COUNT thread, ambil CV dengan FOR UPDATE SKIP LOCKED):
  1 baca PDF (PyMuPDF, urutan per kolom; OCR Tesseract untuk halaman pindaian)
    atau DOCX (python-docx, urutan dokumen)
  2 samarkan data pribadi (regex + nama)      ─► data asli ke skema `pribadi`
  3 ekstraksi terstruktur (LLM → Pydantic, kutipan dicek)
  4 label relevansi + kompetensi (LLM, kutipan dicek)
  5 hitung bulan, gerbang, skor, kategori, tanda (kode)
  6 kemiripan embedding (informasi saja)
  7 simpan + jejak setiap langkah (Postgres) ─► dashboard
  8 notifikasi DingTalk (antrean latar; gagal kirim tidak menggagalkan pemrosesan)
  9 CV dari folder dipindah ke diproses/ atau gagal/
```

Kuota Groq (429) bukan kegagalan: CV kembali ke antrean sesuai Retry-After, dan
semua worker berbagi satu pengatur laju (token dan permintaan per menit). Notifikasi
"gagal" baru dikirim bila CV gagal permanen.

Status: `antre` → `sedang diproses` → `selesai` | `gagal`, lihat
`GET /kandidat/{id}/status` (X-API-Key) atau tabel "Dalam antrean / sedang diproses"
di dashboard. Antrean tahan restart: CV yang macet dikembalikan ke antrean saat app
start. Detail di PRD 3.

Detail aturan ada di PRD:

- gerbang dan bobot skor: bagian 5;
- relevansi pengalaman: bagian 6;
- data pribadi dan etika: bagian 7.

## Teknologi

Rinciannya di PRD 4. Semua layanan gratis; tidak ada layanan yang meminta
metode pembayaran.

| Bagian | Pilihan | Alasan singkat |
| --- | --- | --- |
| Baca PDF | PyMuPDF 1.25.5 | Teks per blok, bisa diurutkan per kolom. Versi dikunci sama di host dan Docker. |
| OCR | Tesseract 5 (eng+ind) di image app | Hanya halaman PDF tanpa lapisan teks; ±6–11 detik per halaman di CPU. Hasilnya ditandai "perlu dicek". |
| Baca DOCX | python-docx 1.2.0 | Paragraf, tabel, kotak teks, header, dan footer sesuai urutan dokumen. |
| LLM | Groq `openai/gpt-oss-20b` | Tier gratis, cepat, mendukung keluaran JSON. Keluarannya divalidasi Pydantic. |
| Embedding | `intfloat/multilingual-e5-small` (CPU) | Lokal dan multibahasa. Hanya informasi (EVALUASI 4). |
| API & dashboard | FastAPI + Jinja2 | Sederhana, tanpa framework JS. |
| Database | PostgreSQL 17 | Jejak setiap langkah dan data pribadi di skema terpisah. |
| Orkestrasi | n8n (self-hosted) | Form Trigger dan pemantauan folder tanpa kode tambahan. |
| Notifikasi | DingTalk custom robot | Kanal HR. Pakai keamanan Additional Signature. |

## Port

Semua port hanya terbuka di `127.0.0.1`.

| Port host | Layanan |
| --- | --- |
| 5433 | PostgreSQL |
| 8200 | App: API `/ingest` dan dashboard |
| 5679 | n8n: editor dan form `/form/lamaran-cv` |

## Menjalankan dari nol

Kebutuhan: Docker Desktop (dengan Compose) dan Python 3.12 (untuk test dan
perintah di host).

### 1. Konfigurasi

```powershell
copy .env.example .env
```

Isi `.env` sendiri. File ini ada di `.gitignore` dan tidak boleh di-commit.

| Variabel | Isi |
| --- | --- |
| `GROQ_API_KEY`, `LLM_MODEL` | Kunci API Groq (console.groq.com) dan `openai/gpt-oss-20b` |
| `POSTGRES_PASSWORD` | Kata sandi database bebas (wajib) |
| `INGEST_API_KEY` | String acak panjang. Dipakai n8n sebagai header `X-API-Key`. |
| `DATABASE_URL` | Hanya untuk perintah di host: `postgresql://cv:<sandi>@127.0.0.1:5433/cv_screening` |
| `DINGTALK_WEBHOOK_URL`, `DINGTALK_SECRET` | Opsional, lihat langkah 5. Kosong = notifikasi dilewati. |
| `RETENSI_HARI` | Opsional. Kosong = retensi nonaktif (tidak ada angka bawaan; diputuskan HR/legal). Diisi N = kandidat lebih tua dari N hari dihapus setiap hari. |
| `DASHBOARD_USER`, `DASHBOARD_PASSWORD` | Akun login dashboard (form `/login`). Wajib: bila salah satu kosong, dashboard menjawab 503. |
| `SESSION_SECRET` | Kunci tanda tangan cookie sesi (acak, panjang). Wajib; mengganti nilainya mengeluarkan semua sesi. |
| `DASHBOARD_URL` | Opsional. Alamat dashboard untuk tautan di notifikasi (bawaan `http://127.0.0.1:8200`). |
| `PIPELINE_TIMEOUT`, `LLM_CACHE_DIR`, `INBOX_DIR` | Opsional, biarkan kosong |
| `WORKER_COUNT` | Jumlah worker antrean (bawaan 1; kuota Groq gratis kecil) |
| `GROQ_TPM`, `GROQ_RPM` | Pengatur laju bersama semua worker (bawaan 8000 token dan 30 permintaan per menit, batas free tier `openai/gpt-oss-20b`; sumber di PRD 3) |
| `MAKS_PERCOBAAN` | Berapa kali CV dikembalikan ke antrean karena 429 sebelum gagal permanen (bawaan 5) |
| `DEMO_ANONIM` | `1` = mode demo anonim untuk presentasi (lihat "Persiapan hari presentasi"); bawaan `0` |

### 2. Jalankan layanan

```powershell
docker compose up -d --build
```

- Saat pertama kali dijalankan, app mengunduh model embedding ke volume
  `hf_cache`, jadi start pertama bisa beberapa menit.
- App memuat skema database dan semua `criteria/*.json` saat start.
- Cek status: http://127.0.0.1:8200/health

### 3. Siapkan n8n

1. Buka http://127.0.0.1:5679 dan buat akun owner.
2. Buat credential: *Overview → Create → Credential → Header Auth*.
   - Name: `cv-screening-api`
   - Header Name: `X-API-Key`
   - Value: isi `INGEST_API_KEY`
3. Import dan publish kedua workflow dari host:

   ```powershell
   python -m venv .venv
   .venv\Scripts\pip install -r requirements-dev.txt
   .venv\Scripts\python n8n/import_workflows.py
   ```

   Script ini menghubungkan credential berdasarkan namanya. File workflow di
   repo tidak menyimpan ID credential maupun API key. Detailnya di
   [n8n/README.md](n8n/README.md).

### 4. Folder inbox

```powershell
mkdir data\inbox\junior_architect
```

### 5. DingTalk (opsional)

1. Di grup DingTalk HR: *Settings → Bots → Add Robot → Custom*.
2. Pilih keamanan **Additional Signature**, lalu salin secret (diawali `SEC`).
3. Salin URL webhook (`https://oapi.dingtalk.com/robot/send?access_token=...`).
4. Isi `DINGTALK_WEBHOOK_URL` dan `DINGTALK_SECRET` di `.env`, lalu jalankan
   `docker compose up -d app`.

Aturan notifikasi (PRD 2):

- **Yang dikirim:** Shortlist, Perlu ditinjau, Tidak lolos yang bertanda
  "gerbang di ambang batas", dan CV yang gagal diproses.
- **Bentuk:** markdown, judul tebal "<Kategori>: <Nama>" (Tidak lolos bertanda:
  "Tidak lolos, perlu dicek: <Nama>"), lalu butir Nama, Lowongan, Kategori, Skor
  (format Indonesia, 49,9), Perlu dikonfirmasi (maks. 3 label, lalu "+N lainnya"),
  Alasan utama (satu frasa), Pertanyaan wawancara yang disarankan (maks. 3,
  bernomor), dan Saran; baris terakhir tautan "[Buka di dashboard](<url>)".
  CV gagal diproses: Berkas, Lowongan, Kategori, Alasan utama, dan Saran.
- **Isi pesan:** teks dari data dan fungsi yang sama dengan halaman detail
  (`app/hr_detail.notification_text`), tanpa istilah teknis, konfirmasi rutin,
  email, telepon, alamat, atau tautan pribadi.
- **Batas kirim:** maksimal 20 pesan per menit.
- **Hasil kirim:** tercatat di jejak langkah kandidat.

## Cara memakai

- **Form lamaran:** http://127.0.0.1:5679/form/lamaran-cv
  - Kandidat memilih lowongan, mengunggah satu CV (PDF atau DOCX), dan mencentang persetujuan.
  - `.doc` lama dan format lain ditolak dengan pesan yang jelas.
  - Kandidat hanya melihat "CV sudah diterima", "CV ini sudah pernah dikirim",
    atau pesan umum bila gagal. Skor dan kategori tidak pernah ditampilkan.
- **Folder:** taruh CV (`.pdf` atau `.docx`) di `data/inbox/<id_lowongan>/`, misalnya
  `data/inbox/junior_architect/`.
  - n8n memeriksa folder tiap menit dan mengirim setiap berkas sekali ke antrean.
  - Setelah CV selesai diproses, worker memindah berkas yang berhasil ke
    `diproses/` dan yang gagal ke `gagal/`. Selama masih di antrean, berkas tetap
    di inbox dan tidak dikirim ulang.
  - Berkas di root `data/inbox/` atau di subfolder yang bukan id lowongan
    tidak diproses.
- **Dashboard:** http://127.0.0.1:8200 (login dengan `DASHBOARD_USER` /
  `DASHBOARD_PASSWORD`; berlaku juga untuk `/ekspor.csv`)
  - Daftar kandidat dengan peringkat, filter, dan urutan.
  - Daftar dalam bahasa HR: tab "Belum diputuskan", "Total diproses", filter
    lowongan, sumber Form/Folder dan format PDF/DOCX.
  - Detail dalam bahasa HR: profil singkat (pengalaman, posisi terakhir,
    pendidikan tertinggi), alasan kategori sebagai kalimat biasa, kartu "Perlu
    dikonfirmasi" (satu kartu per hal, dengan pertanyaannya), saran tindakan,
    syarat wajib, rincian skor, label pekerjaan beserta kutipannya, kompetensi,
    dan kemiripan embedding (informasi). Istilah teknis hanya di bagian rincian.
  - **Lihat CV asli:** CV asli (PDF tampil di browser, DOCX diunduh) dari semua
    jalur, hanya setelah login dan tidak dalam mode demo.
  - Pertanyaan wawancara dibuat dari template per jenis tanda
    (`screening/interview.py`), tanpa LLM, dan menyebut jabatan serta
    perusahaan terkait. Juga ada di kolom CSV `pertanyaan_wawancara`.
  - Tools (versi penilaian v2) dinilai dari bukti pemakaian oleh kode, tanpa
    LLM (`screening/tool_evidence.py`): 100% bila disebut di pengalaman
    kerja/proyek, 50% bila hanya di daftar skill, 0 bila tidak disebut. Detail
    kandidat menampilkan sumber bukti per tool.
  - Tanda "Pengalaman design & build belum terbukti di CV" muncul bila gerbang
    pengalaman Perlu ditinjau (relevan < 24 bulan, relevan + sebagian >= 24).
    Tidak mengubah skor atau kategori.
  - **Keputusan recruiter:** "Lanjut ke wawancara", "Tidak dilanjutkan", atau
    "Tunda, perlu info tambahan" (tanpa pilihan bawaan; kategori sistem tampil
    sebagai petunjuk). Nama peninjau dan alasan wajib diisi; nama peninjau
    terakhir diingat selama sesi. Skor sistem tidak berubah.
  - Kriteria lowongan (hanya baca): http://127.0.0.1:8200/kriteria
  - **Audit:** http://127.0.0.1:8200/audit. Per bahasa CV, sumber, dan format:
    jumlah, persen per kategori, dan rata-rata skor. Juga kesepakatan sistem vs HR
    (matriks kategori) dan sebaran tanda. Kelompok < 10 kandidat diberi peringatan
    sampel kecil. Bahasa CV dideteksi kode dari teks tersamar (`screening/language.py`);
    kandidat lama diisi ulang saat app start, tanpa LLM. Atribut sensitif tidak
    dikumpulkan maupun diaudit (PRD 7).
  - **Hapus data kandidat** (bagian bawah halaman detail): ketik ulang ID
    kandidat, isi nama peninjau dan alasan. Menghapus semua tabel (termasuk data
    pribadi), cache LLM kandidat, dan CV-nya di `data/inbox/<lowongan>/diproses`
    dan `gagal`. Tersisa audit di tabel `audit_hapus` tanpa data pribadi.
- **Retensi:** bila `RETENSI_HARI` diisi, workflow n8n "Retensi Harian"
  (pukul 02.00 WIB) memanggil `POST /retensi/jalankan` (API key) dan menghapus
  kandidat yang lebih tua dari N hari dengan cara yang sama. Kosong = nonaktif.
  Catatan mode cache: menghapus kandidat ikut menghapus cache LLM-nya di
  `data/samples/`, jadi uji ulang CV itu akan memanggil Groq lagi.
- **Ekspor CSV:** http://127.0.0.1:8200/ekspor.csv. Berisi nama, tanpa kontak.

## Persiapan hari presentasi

Satu perintah mengembalikan database utama ke 5 CV contoh, dari cache, **tanpa
Groq** dan **tanpa DingTalk**. Jalankan di host, dari folder project, dengan
layanan Docker sudah hidup dan CV contoh beserta cache-nya ada di `data/samples/`:

```bash
.venv/Scripts/python -m screening.demo_reset              # app kembali ke mode .env
.venv/Scripts/python -m screening.demo_reset --mode-demo  # app dalam mode demo anonim
```

Yang dilakukan:
1. memeriksa PDF dan cache LLM CV Sample 1–5 ada; bila tidak, berhenti sebelum
   mengubah apa pun;
2. menghentikan app (tidak ada worker yang mengambil CV selama reset);
3. backup data database utama ke `data/samples/_backup/demo_reset_<waktu>.sql`;
4. mengosongkan kandidat (audit hapus tetap) dan inbox; berkas inbox dipindah ke
   `data/samples/_backup/demo_reset_<waktu>_inbox/`, tidak dihapus;
5. menjalankan app sementara dalam mode cache, DingTalk kosong, dan `GROQ_API_KEY`
   palsu (cache yang tidak cocok membuat CV gagal, bukan memakai kuota Groq);
6. mengirim CV Sample 1–5 lewat `/ingest` dan menunggu selesai;
7. menjalankan app lagi dengan `.env`, atau dengan `DEMO_ANONIM=1` bila `--mode-demo`.

`.env` tidak diubah. Mode demo dimatikan dengan `docker compose up -d app`.
Mengembalikan isi database sebelum reset (bila perlu):
`TRUNCATE kandidat RESTART IDENTITY CASCADE`, lalu
`docker compose exec -T postgres psql -U cv -d cv_screening < data/samples/_backup/demo_reset_<waktu>.sql`.

**Mode demo anonim** (`DEMO_ANONIM=1`): dashboard, CSV, dan DingTalk menampilkan
"Kandidat N" (N dari nama berkas "CV Sample N", selain itu "Kandidat #<id>") dan
"Perusahaan A, B, ..." per kandidat, termasuk di tanda, alasan, kutipan, dan
pertanyaan wawancara; panel data pribadi dan tombol CV asli disembunyikan
(`/kandidat/{id}/cv` menjawab 404). Data di database tidak diubah. Untuk
screenshot dan presentasi.

## Menambah lowongan

1. Tulis `criteria/<id_lowongan>.json` dengan struktur yang sama seperti
   `criteria/junior_architect.json`.
2. **Validasi kriteria dengan beberapa CV contoh** yang hasilnya sudah
   diketahui HR, sebelum dipakai untuk kandidat sungguhan (lihat "Uji
   kestabilan").
3. Jalankan `docker compose restart app`, lalu buat folder
   `data/inbox/<id_lowongan>/`.
4. Untuk form: tambah pilihan lowongan di workflow, lalu import ulang.

Langkah lengkapnya ada di [n8n/README.md](n8n/README.md#menambah-lowongan-baru).

## Test, e2e, dan uji kestabilan

```powershell
.venv\Scripts\python -m pytest      # test otomatis; tidak butuh .env, Docker, atau Groq
.venv\Scripts\ruff check .
```

`tests/test_deletion_postgres.py` dan `tests/test_queue_postgres.py` (antrean,
`SKIP LOCKED`) memakai Postgres sungguhan dan hanya berjalan bila
`TEST_DATABASE_URL` menunjuk database khusus uji yang namanya berakhiran `_test`
(isinya dikosongkan oleh test), misalnya `cv_screening_test` di container Postgres
yang sama. Cara menjalankannya di dalam container app, dengan URL dibentuk dari
`DATABASE_URL` container tanpa dicetak (bash):

```bash
docker compose exec -T postgres createdb -U cv cv_screening_test   # sekali saja
W="$(pwd -W)"   # Git Bash; di Linux/macOS: W="$(pwd)"
MSYS_NO_PATHCONV=1 docker compose run --rm --no-deps -T \
  -e DINGTALK_WEBHOOK_URL= -e DINGTALK_SECRET= \
  -v "$W/tests:/app/tests:ro" -v "$W/n8n:/app/n8n:ro" -v "$W/screening:/app/screening:ro" \
  -v "$W/app:/app/app:ro" -v "$W/sql:/app/sql:ro" -v "$W/pyproject.toml:/app/pyproject.toml:ro" \
  app sh -c 'pip install -q pytest httpx && \
    TEST_DATABASE_URL="${DATABASE_URL%/*}/cv_screening_test" python -m pytest -q tests'
```

**Load test antrean** (LLM tiruan, CV rekaan, database UJI `cv_screening_test`,
tanpa token Groq): 50 CV dengan 1, 2, dan 4 worker, (a) tanpa batas kuota dan (b)
dengan kuota setara Groq gratis. Hasil dan kesimpulan di `evaluasi/load_test.json`
dan PRD 8. Dijalankan di container app (perlu Postgres dan embedding e5):

```bash
W="$(pwd -W)"   # Git Bash; di Linux/macOS: W="$(pwd)"
MSYS_NO_PATHCONV=1 docker compose run --rm --no-deps -T \
  -e DINGTALK_WEBHOOK_URL= -e DINGTALK_SECRET= -e LLM_CACHE_DIR= \
  -v "$W/evaluasi:/app/evaluasi" app sh -c 'pip install -q httpx && \
    TEST_DATABASE_URL="${DATABASE_URL%/*}/cv_screening_test" python -m screening.loadtest'
```

**Uji end-to-end lewat API.** App harus berjalan. Perintah ini membaca
`INGEST_API_KEY` dari `.env` tanpa mencetaknya.

```powershell
.venv\Scripts\python -m screening.e2e "data/samples/CV Sample 1.pdf" "data/samples/CV Sample 2.pdf"
```

Agar uji tidak memakai kuota Groq, jalankan app dalam mode cache LLM. App lalu
memakai jawaban LLM yang tersimpan di `data/samples/_extracted_json` dan
`_assessed_json`:

```powershell
$env:LLM_CACHE_DIR="data/samples"; docker compose up -d app   # mode cache
Remove-Item Env:LLM_CACHE_DIR; docker compose up -d app        # kembali ke mode default
```

**Uji kestabilan.** Tahap penilaian dijalankan beberapa kali pada hasil
ekstraksi yang sama:

```powershell
.venv\Scripts\python -m screening.stability "data/samples/CV Sample 1.pdf" --runs 3          # memanggil Groq
.venv\Scripts\python -m screening.stability "data/samples/CV Sample 1.pdf" --summary-only     # hanya ringkas hasil tersimpan
```

Untuk lowongan lain, tambahkan `--criteria criteria/<id>.json --out data/samples/_validasi_<id>`.

### Data contoh tidak disertakan

CV contoh dan `Vacancy Detail.pdf` dari perusahaan **tidak ada di repo**,
karena berisi data pribadi dan dokumen internal.

- Untuk menjalankan e2e atau uji kestabilan, letakkan berkasnya di
  `data/samples/` (sudah di `.gitignore`), misalnya
  `data/samples/CV Sample 1.pdf` … `CV Sample 5.pdf`.
- `Vacancy Detail.pdf` hanya rujukan. Kriterianya sudah ditulis tangan di
  `criteria/junior_architect.json`.
- Test otomatis memakai data rekaan dan tidak membutuhkan berkas ini.

## Struktur folder

```
screening/          pipeline: pdf_reader, docx_reader, pii, extract, assess, experience,
                    scoring, tool_evidence, interview, embed, notify, deletion, pipeline, db, config,
                    language (deteksi bahasa CV), e2e, stability, results_export,
                    language_bias (uji bias bahasa, hasil di evaluasi/uji_bahasa.json),
                    rate_limit (pengatur laju Groq), loadtest (evaluasi/load_test.json),
                    demo_reset (reset database untuk presentasi)
app/                FastAPI: main (/ingest, /kandidat/{id}/status, /retensi/jalankan),
                    worker (antrean), inbox (/inbox/pindah),
                    auth (login), dashboard, views, audit (/audit),
                    demo (mode demo anonim)
app/templates/      halaman dashboard (Jinja2)
criteria/           kriteria lowongan (JSON)
sql/schema.sql      skema database; data pribadi di skema `pribadi`
n8n/workflows/      workflow Intake Form, Intake Folder, Retensi Harian (tanpa kredensial)
n8n/import_workflows.py
tests/              test otomatis (data rekaan)
data/samples/       CV contoh dan cache LLM (tidak di-commit)
data/inbox/         folder intake (tidak di-commit)
PRD.md, EVALUASI.md
```

## Keamanan dan data pribadi

- **Kunci dan URL webhook** hanya ada di `.env`, yang tidak di-commit. Nilainya
  tidak pernah dicetak atau ditulis ke log.
- **Penyamaran:** teks yang dikirim ke LLM sudah disamarkan (nama, email, HP,
  alamat, tanggal lahir), dan ada test untuk ini. Data asli disimpan di skema
  `pribadi` dan hanya tampil di dashboard HR.
- **Atribut yang tidak dinilai:** usia, jenis kelamin, agama, status
  pernikahan, foto, dan nama kampus (PRD 7).
- **Antrean:** berkas CV yang menunggu diproses disimpan di skema `pribadi`
  (`pribadi.antrean`) dan dihapus begitu CV selesai atau gagal permanen.
- **CV asli:** disimpan di `pribadi.berkas_cv` (semua jalur), hanya bisa dibuka
  setelah login, tidak tampil dalam mode demo, dan ikut terhapus oleh hapus data
  serta retensi.
- **Endpoint terlindung:** `/ingest`, `/kandidat/{id}/status`, dan `/inbox/*` wajib memakai header
  `X-API-Key`. `/inbox/pindah` hanya menerima nama berkas `.pdf`/`.docx` di dalam
  `data/inbox/<id_lowongan>/` dan tujuan `diproses`/`gagal`. Path traversal
  ditolak.
- **Belum untuk produksi:** dashboard dan form hanya untuk penggunaan lokal dan
  hanya punya satu akun HR, tanpa HTTPS (cookie sesi belum diberi atribut
  Secure karena berjalan di http lokal). Jangan dibuka ke jaringan publik.
- **Login dashboard:** form `/login`, sesi cookie bertanda tangan HMAC (HttpOnly,
  SameSite=Strict, 8 jam), password dibandingkan waktu-konstan
  (`secrets.compare_digest` atas hash), 5 kali gagal dalam 15 menit per IP +
  username dikunci sementara, token CSRF di semua form POST, dan POST dari situs
  lain (Origin/Referer berbeda) ditolak.
- **Hapus data dan retensi:** lihat "Cara memakai". POST hapus wajib login,
  konfirmasi ID, dan asal yang sama (Origin/Referer). `/retensi/jalankan` wajib
  `X-API-Key`.
- **Data contoh:** CV contoh tidak pernah di-commit.
