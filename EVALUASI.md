# Evaluasi PoC CV Screening

Dokumen ini hanya memuat angka yang benar-benar diukur dari data yang tersimpan:

- cache LLM (`data/samples/_extracted_json`, `_assessed_json`; versi v1 di
  `_assessed_json_v1`). Setiap panggilan Groq di cache mencatat token, detik, dan
  jeda batas laju saat panggilan itu dibuat;
- run langsung lewat API (`data/samples/_e2e_live`, versi v1);
- tiga run kestabilan (`data/samples/_stability`, versi v1);
- tabel `jejak_langkah`, `penilaian`, `ekstraksi`, dan `pribadi.data_pribadi`;
- hasil per versi di `evaluasi/hasil_v*.json`, uji bahasa di
  `evaluasi/uji_bahasa.json`, load test di `evaluasi/load_test.json`;
- hasil `pytest`.

Angka yang tidak tersedia ditulis "tidak diukur". Sampel: **5 CV** untuk satu
lowongan (Junior Architect). Model: Groq `openai/gpt-oss-20b`. Semua angka berlaku
untuk n = 5 dan bukan akurasi umum (PRD 8). Kandidat ditulis "Kandidat N" sesuai
nomor berkas CV Sample N; nama asli tidak dicantumkan.

## 1. Hasil akhir (v2.2) dibanding ranking referensi

| Kandidat | Referensi | Sistem: peringkat | Skor | Sistem: kategori | Kategori cocok |
| --- | --- | --- | --- | --- | --- |
| Kandidat 4 | 2, Shortlist | 1 | 85,0 | Shortlist | ya |
| Kandidat 1 | 1, Shortlist | 2 | 80,0 | Perlu ditinjau | **tidak** |
| Kandidat 2 | 3, Shortlist | 3 | 64,0 | Perlu ditinjau | **tidak** |
| Kandidat 3 | 4, Perlu ditinjau | 4 | 49,9 | Perlu ditinjau | ya |
| Kandidat 5 | 5, Tidak lolos | 5 | 40,1 | Tidak lolos | ya |

- **Urutan:** peringkat 3–5 sama persis dengan referensi. Peringkat 1 dan 2
  tertukar (Kandidat 4 dan Kandidat 1), yang menurut PRD 8 boleh terjadi karena
  keduanya sangat dekat. Urutan ini sama di v1 sampai v2.2.
- **Kategori:** cocok 3 dari 5, sama di v1 dan v2.2.
- Hasil v2.2 dihasilkan ulang dari cache pada setiap uji akhir (e2e API dengan 2
  worker, `screening.demo_reset`) dan selalu sama dengan `evaluasi/hasil_v2_2.json`.

### Selisih Kandidat 1 dan Kandidat 2

Keduanya Shortlist di referensi, tetapi Perlu ditinjau di sistem. Penyebabnya
gerbang pengalaman design & build (PRD 5.1), bukan skor atau ambang kategori.

- **Kandidat 1 (skor 80,0):** dari 6 pekerjaan, hanya 1 yang berlabel `relevan`
  (kontraktor: survei, koordinasi, dan monitoring konstruksi; 14 bulan). Empat
  berlabel `sebagian` (desain atau drafting tanpa menyebut keterlibatan
  pembangunan), satu `tidak` (Quality Control). Relevan 14 bulan (< 24), relevan +
  sebagian 107 bulan (≥ 24), jadi Perlu ditinjau. Dua pekerjaan berlabel dari
  jabatan saja karena CV tidak memuat deskripsi kerjanya; keduanya diberi tanda.
- **Kandidat 2 (skor 64,0):** kedua pekerjaan berlabel `sebagian`. Relevan 0
  bulan, relevan + sebagian 63 bulan, jadi Perlu ditinjau.

**Ini keputusan sadar, bukan kesalahan model.** PRD 6.2 mendefinisikan `relevan`
secara ketat sebagai design & build. Kandidat yang kuat di desain tetapi tidak
menuliskan pengalaman lapangan tidak otomatis Shortlist, tetapi juga tidak gugur:
HR yang memutuskan (PRD 7, "kasus ambigu tidak diputuskan otomatis"). Menurunkan
ambang skor tidak mengubah hasil ini; yang mengubahnya hanya definisi `relevan`
atau ambang 24 bulan, dan itu keputusan HR.

## 2. Riwayat versi penilaian

Semua versi memakai prompt ekstraksi yang sama (extract-v3) dan ambang yang sama
(70/50, gerbang 24 bulan). Hasil tiap versi dihitung ulang dari jawaban LLM yang
tersimpan; yang memanggil Groq lagi hanya prompt penilaian baru (assess-v4) dan
coba ulang kutipan (v2.2).

| Kandidat | v1 | v2 (tools) | v2 (assess-v4) | v2.1 | v2.2 |
| --- | --- | --- | --- | --- | --- |
| Kandidat 1 | 90,0 PD | 80,0 PD | 80,0 PD | 80,0 PD | 80,0 PD |
| Kandidat 2 | 64,0 PD | 64,0 PD | 61,5 PD | 61,5 PD | 64,0 PD |
| Kandidat 3 | 58,4 PD | 52,4 PD | 49,9 **TL** | 49,9 PD | 49,9 PD |
| Kandidat 4 | 95,0 SL | 85,0 SL | 85,0 SL | 85,0 SL | 85,0 SL |
| Kandidat 5 | 43,6 TL | 37,6 TL | 40,1 TL | 40,1 TL | 40,1 TL |

SL = Shortlist, PD = Perlu ditinjau, TL = Tidak lolos. Sumber: `hasil_v1.json`,
`hasil_v2_tools.json`, `hasil_v2.json`, `hasil_v2_1.json`, `hasil_v2_2.json`.

- **v1:** aturan awal PRD. Tools bernilai penuh bila disebut di mana pun di CV.
- **v2, tools dari bukti pemakaian (PRD 5.2).** Apa: per tool 100% bila dipakai di
  pengalaman kerja/proyek, 50% bila hanya di daftar skill, 0 bila tidak disebut;
  dihitung kode tanpa LLM. Kenapa: tool yang hanya didaftar di bagian skill
  mendapat nilai sama dengan yang terbukti dipakai. Dampak (jawaban LLM v1 yang
  sama): komponen tools turun pada 4 dari 5 kandidat (mis. Kandidat 1 dan 4: 100 →
  50), total turun 6,0–10,0 poin; kategori dan urutan tidak berubah.
- **v2, prompt penilaian assess-v4 (PRD 5.2).** Apa: kutipan wajib disalin persis
  dari CV dalam bahasa aslinya, tanpa diterjemahkan atau diringkas. Kenapa: kode
  menolak kutipan yang tidak ada persis di CV, jadi kutipan yang diterjemahkan
  atau diringkas membuat nilai kompetensi menjadi 0. Dampak: tiga nilai
  kompetensi berubah satu tingkat (±2,5 poin). Kandidat 2 turun karena satu
  kutipan tetap ditolak; Kandidat 3 dan 5 bergeser sebesar variasi antar-run yang
  terukur (bagian 3), sehingga tidak bisa dipisahkan dari variasi LLM. Kandidat 3
  turun ke 49,9 dan menjadi Tidak lolos.
- **v2.1, zona dekat ambang (PRD 5.3).** Apa: skor dalam jarak 2,5 dari ambang
  diberi tanda; 47,5 sampai < 50 tanpa gerbang Gugur menjadi Perlu ditinjau. Kenapa:
  variasi antar-run terukur ±2,5, jadi Kandidat 3 bisa jatuh di kedua sisi ambang 50
  hanya karena variasi LLM. Dampak: Kandidat 3 kembali Perlu ditinjau dengan tanda
  "skor di dekat ambang bawah"; skor tidak berubah.
- **v2.2, coba ulang kutipan (PRD 5.2).** Apa: kutipan yang tidak ditemukan diminta
  ulang sekali ke LLM, hanya untuk item itu, dan tetap harus persis. Kenapa: nilai
  yang benar bisa hilang hanya karena kutipannya tidak disalin persis. Dampak:
  1 kutipan diulang pada 5 CV (Kandidat 2, kompetensi perencanaan & monitoring),
  berhasil, dan skor kembali 64,0. Biaya 1 panggilan, 820 token. Pada uji bahasa
  (bagian 4), 1 kutipan diulang dan berhasil.
- **v2.2, perubahan tanda saja: perkiraan lulus sudah lewat (PRD 5.4).** Apa:
  pendidikan berstatus "perkiraan lulus" dengan tahun lulus < tahun proses diberi
  tanda "perkiraan lulus sudah lewat", yang MENGGANTIKAN tanda status pendidikan
  biasa untuk pendidikan itu (satu tanda, bukan dua). Pertanyaan wawancara: "Apakah
  Anda sudah lulus? Mohon lampirkan ijazah atau surat keterangan lulus." Kenapa:
  perkiraan lulus yang sudah lewat perlu dibuktikan dengan ijazah, bukan ditanya
  jadwal kuliahnya. Dampak: versi penilaian tetap v2.2; skor, kategori, komponen,
  gerbang, dan bulan tidak berubah (e2e mode cache identik dengan
  `hasil_v2_2.json`, yang memang tidak memuat tanda). Teks tanda berubah pada
  Kandidat 1 (perkiraan lulus 2023) dan Kandidat 4 (S2, perkiraan lulus 2025);
  jumlah tanda per kandidat tetap sama. Terlihat di dashboard, CSV, notifikasi
  DingTalk, dan sebaran tanda di audit.

## 3. Uji kestabilan (3 run × 5 CV, versi v1)

Tahap penilaian (prompt assess-v1) dijalankan 3 kali pada hasil ekstraksi yang
sama, dengan `screening.stability --summary-only`:

| CV | Label relevansi (3 run) | Kategori (3 run) | Skor run 1 / 2 / 3 | Yang berubah |
| --- | --- | --- | --- | --- |
| Kandidat 1 | sama (6 pekerjaan) | Perlu ditinjau ×3 | 90,0 / 90,0 / 90,0 | tidak ada |
| Kandidat 2 | sama (2) | Perlu ditinjau ×3 | 64,0 / 64,0 / 66,5 | perencanaan & monitoring 1 → 2 |
| Kandidat 3 | sama (2) | Perlu ditinjau ×3 | 55,9 / 55,9 / 55,9 | tidak ada |
| Kandidat 4 | sama (3) | Shortlist ×3 | 95,0 / 95,0 / 95,0 | tidak ada |
| Kandidat 5 | sama (2) | Tidak lolos ×3 | 46,1 / 46,1 / 43,6 | pemodelan/visualisasi 1 → 0 |

- **Label relevansi:** 15 label × 3 run, 0 berubah.
- **Kategori:** 5 dari 5 CV sama di ketiga run.
- **Kompetensi:** 2 dari 25 nilai berbeda satu tingkat antar-run; dampaknya 2,5
  poin. Angka ±2,5 inilah dasar zona dekat ambang v2.1.
- **Kutipan yang menyalin teks lowongan:** pada satu run, LLM memberi nilai 2
  dengan kutipan yang berasal dari tanggung jawab lowongan (ikut di prompt), bukan
  dari CV. Pemeriksaan kutipan oleh kode menolaknya (nilai 0, `dibatalkan`).
- **Run langsung v1 (`_e2e_live`):** hasil ekstraksi Kandidat 5 sedikit berbeda
  dari run pengembangan, dan satu label pekerjaan berubah `tidak` → `sebagian`,
  sehingga gerbang pengalaman berubah Gugur → Perlu ditinjau (43,6 Tidak lolos
  vs 75,1 Perlu ditinjau). Ini dasar tanda "gerbang di ambang batas" (PRD 5.4):
  kode memeriksa apakah mengubah satu label cukup untuk mengubah gerbang.
- **Kestabilan versi v2.x (assess-v4):** tidak diukur dengan 3 run.

## 4. Uji bahasa (en vs id, v2.2)

`python -m screening.language_bias`, hasil `evaluasi/uji_bahasa.json`. Kandidat 2
dan 4, masing-masing versi Inggris (asli) dan Indonesia (terjemahan AI, belum
diperiksa penerjemah), template PDF sama, satu run per versi, langsung ke Groq.

| Kandidat | Total en / id | Kategori en / id | Label | Kompetensi | Token en / id |
| --- | --- | --- | --- | --- | --- |
| Kandidat 2 | 64,0 / 64,0 | Perlu ditinjau / sama | sama | sama | 7.117 / 7.941 |
| Kandidat 4 | 85,0 / 85,0 | Shortlist / sama | sama | sama | 9.650 / 10.547 |

- Tidak ada selisih skor atau kategori antara versi bahasa.
- Kandidat 4 versi Inggris memerlukan 1 coba ulang kutipan (berhasil). Sebelum
  v2.2 (tanpa coba ulang), skornya 80,0 vs 85,0 versi Indonesia.
- Versi Indonesia memakai 9–12% token lebih banyak.
- **Batas uji:** n = 2, satu run per versi, terjemahan oleh AI. Indikatif, bukan
  bukti tidak ada bias bahasa.

## 5. OCR (CV hasil gambar)

`python -m screening.language_bias ocr` di container: Kandidat 4 (en dan id)
dijadikan PDF gambar (tanpa lapisan teks) lalu diproses dengan OCR Tesseract.

| Versi | Halaman OCR | Detik OCR per halaman | Kemiripan teks vs PDF teks | Skor, kategori (teks / OCR) | Token (teks / OCR) |
| --- | --- | --- | --- | --- | --- |
| en | 2 | 11,0 dan 5,7 | 0,998 | 85,0 Shortlist / sama | 9.650 / 9.750 |
| id | 2 | 9,6 dan 7,3 | 1,000 | 85,0 Shortlist / sama | 10.547 / 18.315 |

- Label, kompetensi, dan bukti tools sama antara versi teks dan versi OCR.
- Versi id OCR memakai 18.315 token karena ekstraksinya memerlukan 2 panggilan;
  penyebab panggilan pertama gagal tidak dianalisis lebih jauh.
- Baca PDF dengan OCR: 17,2–17,9 detik per CV dua halaman (tanpa OCR: < 0,1 detik).
- **Batas uji:** satu CV, dan PDF gambarnya dibuat dari PDF teks (bersih, lurus),
  bukan hasil pindai kertas. Akurasi OCR pada pindaian sungguhan tidak diukur.

## 6. Temuan embedding

Model `intfloat/multilingual-e5-small` (CPU, di Docker). Kemiripan deskripsi kerja
dengan tanggung jawab lowongan (15 pekerjaan, 5 CV): semua di rentang 0,81–0,87,
rentang ketiga label tumpang tindih, dan rata-rata `sebagian` (0,852) justru di
atas `relevan` (0,849). Embedding hanya ditampilkan sebagai informasi, tanpa tanda
dan tanpa pengaruh ke skor (PRD 6.2). Waktu embedding per CV: 0,19–0,48 detik
(load test, 1–4 worker).

## 7. Token, waktu, dan biaya

**Biaya layanan:** Rp0. Groq tier gratis tanpa metode pembayaran; embedding dan
OCR lokal.

**v2.2 per CV** (ekstraksi + penilaian + coba ulang kutipan). Token dari
`jejak_langkah` setelah `screening.demo_reset`. Dalam mode cache, jejak mencatat
token panggilan asli tetapi detiknya adalah waktu membaca cache, jadi waktu LLM
diambil dari `calls[].seconds` di file cache (waktu saat panggilan Groq itu dibuat).

| CV | Ekstraksi | Penilaian | Coba ulang | Total token | Waktu LLM (detik) | Panggilan |
| --- | --- | --- | --- | --- | --- | --- |
| Kandidat 1 | 5.027 | 4.684 | 0 | 9.711 | 8,06 | 2 |
| Kandidat 2 | 4.244 | 3.536 | 820 | 8.600 | 7,22 | 3 |
| Kandidat 3 | 4.878 | 2.809 | 0 | 7.687 | 6,84 | 2 |
| Kandidat 4 | 4.633 | 11.169 | 0 | 15.802 | 13,31 | 3 |
| Kandidat 5 | 4.071 | 3.520 | 0 | 7.591 | 8,45 | 2 |
| **Total** | 22.853 | 25.718 | 820 | **49.391** | **43,88** | 12 |

- **Rata-rata v2.2:** 9.878 token dan 8,8 detik LLM per CV (prompt 18.790,
  completion 30.601).
- **Kandidat 4:** jawaban penilaian pertama terpotong batas 4.096 token jawaban
  (validasi Pydantic gagal, "jawaban terpotong"), lalu diulang. Panggilan yang
  terpotong itu memakai 5.785 token.

**Dibanding v1:**

| | Token per CV | Waktu LLM per CV | Sumber |
| --- | --- | --- | --- |
| v1, cache pengembangan | 7.887 (6.679–9.390) | 6,4 detik | `_assessed_json_v1` + `_extracted_json` |
| v1, run langsung API | 7.559 (6.393–9.421) | 6,4 detik | `jejak_langkah` run `_e2e_live` |
| v2.2, cache | 9.878 (7.591–15.802) | 8,8 detik | `jejak_langkah` + `_assessed_json` |

- Ekstraksi sama di v1 dan v2.2 (panggilan yang sama di cache). Kenaikan berasal
  dari penilaian assess-v4: 16.582 → 25.718 token untuk 5 CV, termasuk 5.785 token
  dari jawaban Kandidat 4 yang terpotong, ditambah 820 token coba ulang.
- **Batas laju Groq gratis:** pada panggilan yang tersimpan di cache v2.2, 8 dari
  12 panggilan menunggu batas laju, total 197 detik (4,5 kali waktu LLM). Pada run
  langsung v1: 7 dari 10 panggilan, total 183 detik.
- **Langkah non-LLM** (mode cache, Docker): baca PDF < 0,1 detik, penyamaran dan
  skor < 0,01 detik, embedding 0,19–0,48 detik.
- **Waktu end-to-end per CV dengan Groq sungguhan pada v2.2:** tidak diukur
  (semua run v2.2 lewat API memakai cache).
- **Kapasitas harian:** tidak diukur.

## 8. Load test antrean (LLM tiruan)

`python -m screening.loadtest`, hasil `evaluasi/load_test.json`. 50 CV rekaan,
database uji, LLM tiruan dengan latensi dan token rata-rata panggilan Groq
sungguhan di cache (ekstraksi 3,52 detik dan 4.571 token; penilaian 4,18 detik dan
4.286 token).

| Skenario | Worker | CV/menit | Latensi p50 | p95 | Non-LLM per CV |
| --- | --- | --- | --- | --- | --- |
| (a) tanpa kuota | 1 | 7,5 | 200 dtk | 383 dtk | 0,20 dtk |
| (a) tanpa kuota | 2 | 14,8 | 106 dtk | 194 dtk | 0,27 dtk |
| (a) tanpa kuota | 4 | 27,4 | 59 dtk | 100 dtk | 0,48 dtk |
| (b) 8K TPM / 30 RPM | 1 | 0,91 | 27 mnt | 52 mnt | 0,19 dtk |
| (b) 8K TPM / 30 RPM | 2 | 0,91 | 27 mnt | 52 mnt | 0,21 dtk |
| (b) 8K TPM / 30 RPM | 4 | 0,91 | 27 mnt | 52 mnt | 0,22 dtk |

Latensi dihitung dari CV dikirim sampai selesai. 50 CV dikirim sekaligus, jadi
sebagian besar latensi adalah waktu antre.

- **Bottleneck dengan Groq gratis:** kuota token per menit. Satu CV tiruan ±8.860
  token, jadi maksimal 0,90 CV/menit, dan itu sudah tercapai dengan 1 worker.
  Worker tambahan tidak menambah throughput, hanya menambah 429 (antre ulang 0 / 2 /
  5 untuk 1 / 2 / 4 worker). `WORKER_COUNT=1` tetap bawaan.
- **Tanpa kuota:** bottleneck-nya latensi LLM; throughput naik hampir linier dengan
  worker.
- **Kode bukan bottleneck:** waktu non-LLM di bawah 7% waktu LLM, hampir seluruhnya
  embedding.
- 300 CV di 6 kombinasi: 0 gagal, 0 diproses ganda.
- Selama uji ini, pengatur laju model jendela 60 detik ternyata hanya memuat satu
  panggilan ±4.500 token per menit (throughput setengah kuota). Diganti ember token
  dengan kalibrasi perkiraan dan kelebihan 15% (PRD 3).
- **Batas uji:**
  - LLM tiruan berlatensi tetap; Groq sungguhan bisa melambat saat paralel, jadi
    angka (a) 4 worker adalah batas atas;
  - token per CV tiruan (±8.860) memakai rata-rata panggilan, bukan rata-rata per
    CV v2.2 (9.878, termasuk jawaban terpotong dan coba ulang); dengan angka v2.2
    throughput (b) akan sedikit lebih rendah, tetapi ini tidak diukur;
  - **batas token harian Groq (200K token/hari menurut dokumentasi) tidak
    dimodelkan**; yang dimodelkan hanya batas per menit;
  - skenario (b) memakai sumbu waktu LLM yang dipercepat 10 kali;
  - CV rekaan satu halaman tanpa OCR.

## 9. Pengujian sistem

**Test otomatis akhir:** 527 test (518 di host + 9 yang memerlukan Postgres; di
container app dengan database `cv_screening_test` semua 527 jalan, 0 dilewati).
`ruff check .` dan `ruff format --check .` bersih.

| Area | File (jumlah test) |
| --- | --- |
| Baca CV | test_pdf_reader (14), test_docx_reader (10) |
| Data pribadi | test_pii (24), test_deletion (19), test_deletion_postgres (3), test_demo (9) |
| LLM | test_extract (33), test_assess (16), test_quote_retry (3), test_language_bias (4) |
| Perhitungan | test_experience (10), test_scoring (51), test_tool_evidence (20), test_interview (16), test_embed (3) |
| API, antrean, laju | test_api (14), test_queue (6), test_queue_postgres (5), test_rate_limit (13), test_config (9) |
| Dashboard | test_dashboard (59), test_audit (9), test_login (21), test_hr_detail (19), test_hr_format (18) |
| Intake dan notifikasi | test_inbox (49), test_n8n_workflows (26), test_notify (31) |
| Evaluasi dan alat | test_e2e (1), test_stability (2), test_results_export (2), test_loadtest (5), test_demo_reset (3) |

**Uji end-to-end yang dijalankan:**

- **API dengan antrean, mode cache, `WORKER_COUNT=2`:** 5 CV, hasil sama dengan
  `hasil_v2_2.json`; tiap kandidat tepat 1 langkah baca PDF dan 1 baris skor.
- **Form n8n (mode cache):** CV diterima dengan pesan "CV sudah diterima.", hasil
  sama dengan CV yang sama lewat API. Sebelumnya (v1): duplikat mendapat "CV ini
  sudah pernah dikirim.", file `.txt` ditolak di n8n.
- **Folder n8n (mode cache):** CV dikirim n8n sekali, worker memindahkannya ke
  `diproses/`. Sebelumnya (v1): PDF rusak masuk `gagal/`, berkas di luar folder
  lowongan dilewati.
- **`screening.demo_reset`:** setiap kali dijalankan, 5 CV selesai dengan hasil
  v2.2, notifikasi DingTalk 5 kali "dilewati", 0 token Groq baru.
- **DingTalk sungguhan:** 6 pesan (1 Shortlist, 3 Perlu ditinjau, 1 Tidak lolos
  bertanda ambang batas, 1 gagal diproses), semuanya `ok`, pada versi v1. Format
  akhir (markdown bahasa HR: Nama, Lowongan, Kategori, Skor, Perlu dikonfirmasi,
  Alasan utama, Pertanyaan, Saran, tautan dashboard) dikirim sungguhan sebagai
  pesan contoh mode demo dari data tersimpan (Kandidat 5, Tidak lolos bertanda),
  `ok`. Pesan gagal diproses dan aturan 429 di app pada format akhir hanya diuji
  dengan server palsu.

**Kebocoran data pribadi:**

- **Database (diukur ulang setelah reset akhir):** dari 18 nilai pribadi yang
  terdeteksi pada 5 kandidat (5 nama, 5 email, 5 telepon, 2 alamat, 1 tanggal
  lahir), 0 muncul di teks tersamar yang dikirim ke LLM.
- **Batasan:** data pribadi yang tidak terdeteksi regex tidak bisa diperiksa
  dengan cara ini; persentasenya tidak diukur.
- **Test otomatis:** prompt ekstraksi dan penilaian tanpa data pribadi; CSV tanpa
  kontak; DingTalk tanpa email, telepon, alamat, dan LinkedIn; mode demo tanpa
  nama, email, telepon, atau nama perusahaan asli di HTML, CSV, dan DingTalk.

## 10. Keterbatasan dan langkah berikutnya

- **Sampel kecil:** 5 CV, satu penilai referensi, bukan HR (PRD 8). Kecocokan
  kategori 3/5 bukan akurasi.
- **Variasi LLM tetap ada:** ±2,5 poin antar-run, dan satu label bisa berubah bila
  ekstraksi sedikit berbeda. Zona dekat ambang dan tanda ambang batas
  memitigasinya, tidak menghilangkannya. Kestabilan v2.x tidak diukur dengan
  beberapa run.
- **OCR:** hanya diuji pada PDF gambar buatan dari PDF teks; pindaian sungguhan
  tidak diuji.
- **Kuota gratis:** batas per menit membatasi throughput ±0,9 CV/menit; batas
  harian dan kapasitas harian tidak diukur. Pengatur laju hanya berlaku di satu
  proses app.
- **Satu lowongan** yang kriterianya divalidasi (Junior Architect).
- **Deploy:** lokal di `127.0.0.1` dengan login form satu akun HR; tanpa
  HTTPS dan hak akses per peran.
- **Langkah berikutnya:**
  - validasi dengan data dan keputusan HR yang sesungguhnya untuk mengevaluasi
    definisi `relevan`, ambang 24 bulan, dan ambang 70/50;
  - uji kestabilan v2.2 (beberapa run) dan run langsung dengan Groq untuk waktu
    end-to-end;
  - uji OCR pada CV hasil pindai sungguhan.
