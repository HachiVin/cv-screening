# Evaluasi PoC CV Screening

Dokumen ini hanya memuat angka yang benar-benar diukur dari data yang tersimpan:

- cache LLM run pengembangan (`data/samples/_extracted_json`, `_assessed_json`);
- run langsung lewat API (`data/samples/_e2e_live`);
- tiga run kestabilan (`data/samples/_stability`, diringkas dengan
  `python -m screening.stability ... --summary-only`);
- tabel `jejak_langkah`, `penilaian`, `ekstraksi`, dan `pribadi.data_pribadi` di
  database;
- hasil `pytest`.

Skor pada kedua run dihitung ulang dengan kode saat ini dari jawaban LLM yang
tersimpan, tanpa memanggil Groq lagi. Angka yang tidak tersedia ditulis
"tidak diukur".

Sampel: **5 CV** untuk satu lowongan (Junior Architect). Model: Groq
`openai/gpt-oss-20b`. Semua angka berlaku untuk n = 5 dan bukan akurasi umum
(PRD 8). Kandidat ditulis "Kandidat N" sesuai nomor berkas CV Sample N; nama
asli tidak dicantumkan.

## 1. Perbandingan dengan ranking referensi (PRD 8)

| Kandidat | Referensi | Sistem: peringkat | Skor | Sistem: kategori | Kategori cocok |
| --- | --- | --- | --- | --- | --- |
| Kandidat 4 | 2, Shortlist | 1 | 95,0 | Shortlist | ya |
| Kandidat 1 | 1, Shortlist | 2 | 90,0 | Perlu ditinjau | **tidak** |
| Kandidat 2 | 3, Shortlist | 3 | 64,0 | Perlu ditinjau | **tidak** |
| Kandidat 3 | 4, Perlu ditinjau | 4 | 58,4 | Perlu ditinjau | ya |
| Kandidat 5 | 5, Tidak lolos | 5 | 43,6 | Tidak lolos | ya |

- **Urutan:** peringkat 3–5 sama persis dengan referensi. Peringkat 1 dan 2
  tertukar (Kandidat 4 dan Kandidat 1), yang menurut PRD 8 boleh terjadi karena keduanya
  sangat dekat.
- **Kategori:** cocok 3 dari 5.

### Selisih Kandidat 1 dan Kandidat 2

Keduanya Shortlist di referensi, tetapi Perlu ditinjau di sistem. Penyebabnya
gerbang pengalaman design & build (PRD 5.1), bukan skor atau ambang 70/50.

- **Kandidat 1 (skor 90,0):** dari 6 pekerjaan, hanya 1 yang berlabel `relevan`
  (kontraktor: survei, koordinasi, dan monitoring konstruksi; 14 bulan).
  - Empat pekerjaan berlabel `sebagian`: Interior Designer, Architectural
    Drafter, Interior Architect, dan desain interior. Alasannya desain atau
    drafting tanpa menyebut keterlibatan pembangunan.
  - Satu pekerjaan berlabel `tidak` (Quality Control).
  - Hasilnya relevan 14 bulan (< 24) dan relevan + sebagian 107 bulan (≥ 24),
    jadi masuk Perlu ditinjau.
  - Dua pekerjaan berlabel dari jabatan saja, karena CV tidak memuat deskripsi
    kerjanya. Keduanya diberi tanda "relevansi dari jabatan saja".
- **Kandidat 2 (skor 64,0):** kedua pekerjaan (Architect, Architectural Designer
  Intern) berlabel `sebagian`, karena desain tanpa keterlibatan pembangunan.
  Hasilnya relevan 0 bulan dan relevan + sebagian 63 bulan, jadi masuk Perlu
  ditinjau.

**Ini keputusan sadar, bukan kesalahan model.** PRD 6.2 mendefinisikan
`relevan` secara ketat sebagai design & build: desain sampai pembangunan atau
supervisi. Desain tanpa bukti keterlibatan pembangunan di CV masuk `sebagian`.
Akibatnya, kandidat yang kuat di desain tetapi tidak menuliskan pengalaman
lapangan tidak otomatis masuk Shortlist. Mereka juga tidak gugur: keduanya
masuk Perlu ditinjau agar HR yang memutuskan, sesuai PRD 7 ("kasus ambigu tidak
diputuskan otomatis").

Menurunkan ambang skor tidak mengubah hasil ini, karena Kandidat 1 sudah 90,0.
Hasilnya baru berubah kalau definisi `relevan` atau ambang 24 bulan di
gerbang diubah, dan perubahan itu harus diputuskan HR.

## 2. Uji kestabilan (3 run × 5 CV)

Tahap penilaian (label relevansi + kompetensi) dijalankan 3 kali pada hasil
ekstraksi yang sama. Hasil dari `screening.stability --summary-only`:

| CV | Label relevansi (3 run) | Kategori (3 run) | Skor run 1 / 2 / 3 | Yang berubah |
| --- | --- | --- | --- | --- |
| Kandidat 1 | sama (6 pekerjaan) | Perlu ditinjau ×3 | 90,0 / 90,0 / 90,0 | tidak ada (lihat kutipan di bawah) |
| Kandidat 2 | sama (2) | Perlu ditinjau ×3 | 64,0 / 64,0 / 66,5 | kompetensi perencanaan & monitoring 1 → 2 |
| Kandidat 3 | sama (2) | Perlu ditinjau ×3 | 55,9 / 55,9 / 55,9 | tidak ada |
| Kandidat 4 | sama (3) | Shortlist ×3 | 95,0 / 95,0 / 95,0 | tidak ada |
| Kandidat 5 | sama (2) | Tidak lolos ×3 | 46,1 / 46,1 / 43,6 | kompetensi pemodelan/visualisasi 1 → 0 |

- **Label relevansi:** 15 label pekerjaan × 3 run, 0 berubah.
- **Kategori:** 5 dari 5 CV sama di ketiga run.
- **Kompetensi:** 2 dari 25 nilai (5 CV × 5 kompetensi) tidak sama di ketiga
  run, masing-masing berbeda satu tingkat. Dampaknya ke skor 2,5 poin, sesuai satu tingkat kompetensi
  (bobot 25%, skala 0–10).
- **Token per run penilaian:** 2.385–4.422.
- **Dibandingkan dengan run lain:** di cache pengembangan, Kandidat 3 mendapat
  58,4 (pemodelan 0, perencanaan 1). Di ketiga run kestabilan dan run
  langsung, ia mendapat 55,9 (pemodelan 2, perencanaan 0). Kategorinya sama di
  kelima run.

### Kutipan yang menyalin teks lowongan

Pada run 3, untuk Kandidat 1, LLM memberi kompetensi supplier/material nilai 2
dengan kutipan "Working with suppliers to source and procure specs of
interior".

- Kalimat itu berasal dari tanggung jawab lowongan (Vacancy Detail.pdf,
  disalin ke `criteria/junior_architect.json` dan ikut di prompt), bukan dari
  CV.
- Teks CV yang disamarkan tidak memuat kata "supplier" sama sekali.
- Pemeriksaan kutipan oleh kode menolaknya. Nilai menjadi 0 dan dicatat
  sebagai `dibatalkan`, sesuai PRD 5.2.
- Skor tetap 90,0, sama dengan run 1 dan 2 yang memberi nilai 0.

Di cache ekstraksi pengembangan dan run langsung, jumlah kutipan ekstraksi yang
gagal dicek adalah 0 untuk kelima CV.

## 3. Temuan run langsung: label Kandidat 5 berubah

Pada run langsung lewat API (`_e2e_live`):

- **Teks masukan:** teks CV yang disamarkan identik dengan run pengembangan
  untuk kelima CV (hash sama).
- **Hasil ekstraksi:** identik untuk 3 CV, tetapi berbeda untuk Kandidat 1 dan Kandidat 5.
  Akibatnya, masukan tahap penilaian untuk keduanya sedikit berbeda.
- **Kandidat 1:** labelnya tetap sama.
- **Kandidat 5:** pekerjaan #0 berubah dari `tidak` menjadi `sebagian`.

| Kandidat 5 | Run pengembangan | Run langsung |
| --- | --- | --- |
| Label pekerjaan #0 | tidak | sebagian |
| Bulan relevan / sebagian | 7 / 0 | 7 / 62 |
| Gerbang pengalaman | Gugur | Perlu ditinjau |
| Skor, kategori | 43,6, Tidak lolos | 75,1, Perlu ditinjau |

Satu label bisa memindahkan kandidat dari Tidak lolos ke Perlu ditinjau. Di
run langsung yang sama, skor Kandidat 3 juga bergeser karena kompetensi (58,4 →
55,9), tetapi kategorinya tetap.

**Solusi: tanda "gerbang di ambang batas" (PRD 5.4).**

- **Cara kerja:** kode memeriksa apakah mengubah satu label pekerjaan cukup
  untuk mengubah hasil gerbang. Kalau ya, kandidat diberi tanda, misalnya
  "gerbang pengalaman menjadi Perlu ditinjau bila pekerjaan #0 … dinilai
  sebagian (relevan + sebagian 69 bulan)". Angka 69 bulan ini sama dengan
  hasil run langsung.
- **Kategori tidak diubah.** Gerbang dan skor tetap dihitung kode (CLAUDE.md).
- **Notifikasi:** Tidak lolos yang bertanda ini tetap dikirim ke DingTalk
  dengan judul "CV Tidak lolos, perlu dicek: …".
- **Mengapa bukan embedding:** memakai embedding untuk memutuskan label sudah
  dipertimbangkan dan ditolak (lihat bagian 4).

## 4. Temuan embedding

Model `intfloat/multilingual-e5-small` (CPU, di Docker). Kemiripan gabungan
deskripsi kerja dengan tanggung jawab lowongan, dari tabel `penilaian`:

| Label LLM | Jumlah pekerjaan | Min | Maks | Rata-rata |
| --- | --- | --- | --- | --- |
| relevan | 4 | 0,842 | 0,856 | 0,849 |
| sebagian | 9 | 0,837 | 0,870 | 0,852 |
| tidak | 2 | 0,813 | 0,841 | 0,827 |
| semua | 15 | 0,813 | 0,870 | – |

- **Nilai menumpuk:** semua nilai ada di rentang 0,81–0,87, dan rentang ketiga
  label saling tumpang tindih.
- **Tidak bisa membedakan label:** rata-rata `sebagian` justru sedikit di atas
  `relevan`, jadi tidak ada ambang yang memisahkan label.
- **Keputusan:** embedding hanya ditampilkan di dashboard sebagai informasi.
  Tidak ada tanda dan tidak memengaruhi skor (PRD 6.2).
- **Waktu langkah embedding per CV:** 0,18–1,64 detik (mode cache, CPU,
  `jejak_langkah`).

## 5. Biaya dan waktu

**Biaya layanan:** Rp0. Groq dipakai di tier gratis tanpa metode pembayaran.
Embedding berjalan lokal.

Token dan waktu per CV pada run langsung lewat API (2 panggilan LLM per CV:
ekstraksi + penilaian):

| CV | Token ekstraksi | Token penilaian | Total token | Waktu LLM (detik) | Jeda batas laju Groq (detik) |
| --- | --- | --- | --- | --- | --- |
| Kandidat 1 | 4.638 | 4.033 | 8.671 | 7,47 | 0 |
| Kandidat 2 | 4.259 | 2.454 | 6.713 | 5,86 | 51 |
| Kandidat 3 | 4.227 | 2.368 | 6.595 | 5,69 | 27 |
| Kandidat 4 | 5.154 | 4.267 | 9.421 | 7,68 | 56 |
| Kandidat 5 | 3.840 | 2.553 | 6.393 | 5,21 | 49 |
| **Total 5 CV** | 22.118 | 15.675 | **37.793** | **31,91** | **183** |

- **Token:** rata-rata 7.559 per CV (6.393–9.421). Prompt 16.157 token dan
  completion 21.636 token. Completion lebih besar karena model memakai
  penalaran.
- **Waktu proses LLM:** rata-rata 6,4 detik per CV.
- **Dampak batas laju Groq gratis:** 7 dari 10 panggilan harus menunggu 21–31
  detik. Total waktu tunggu (183 detik) hampir 6 kali waktu proses LLM (31,9
  detik). Pada tier gratis, batas laju lebih menentukan daripada kecepatan
  model.
- **Run pengembangan:** total token per CV 6.679–9.390.
- **Waktu end-to-end per CV pada run langsung:** tidak diukur (tidak
  tersimpan).
- **Langkah non-LLM** (mode cache, Docker, dari `jejak_langkah`): baca PDF
  0,01–0,09 detik, penyamaran < 0,01 detik, skor < 0,01 detik. `/ingest` dalam
  mode cache selesai dalam 0,3–4,7 detik per CV.
- **Angka batas kuota Groq** (token per menit dan per hari) dan berapa CV per
  hari yang muat: tidak diukur.

## 6. Pengujian sistem

**Test otomatis:** 239 test lulus. `ruff check .` bersih.

| File | Test | Cakupan |
| --- | --- | --- |
| test_pdf_reader | 11 | urutan baca per kolom, deteksi PDF tanpa teks |
| test_pii | 20 | penyamaran email, HP, tanggal lahir, alamat, nama |
| test_extract | 32 | validasi Pydantic, cek kutipan, teks ke LLM sudah disamarkan |
| test_assess | 10 | label, rubrik, kutipan tidak ditemukan → 0, tidak ada data pribadi di prompt |
| test_experience | 10 | gabung periode, bulan per label |
| test_scoring | 33 | gerbang, skor, kategori, tanda, tanda di ambang batas |
| test_embed | 3 | kemiripan (informasi saja) |
| test_api | 11 | `/ingest`, API key, duplikat, 429 + Retry-After |
| test_dashboard | 16 | daftar, detail, keputusan HR, CSV tanpa kontak |
| test_inbox | 46 | keamanan `/inbox/pindah` dan `/inbox/lowongan` |
| test_n8n_workflows | 10 | isi workflow: tanpa API key/ID credential, retry, field percobaan |
| test_notify | 34 | tanda tangan DingTalk, kategori, isi tanpa kontak, coba ulang, batas 20/menit, aturan 429 |
| test_e2e, test_stability | 3 | perintah e2e dan ringkasan kestabilan |

**Uji end-to-end yang dijalankan** (mode cache LLM, kecuali disebut lain):

- **API (`python -m screening.e2e`):** 5 CV menghasilkan skor dan kategori yang
  sama dengan perhitungan di host (tabel bagian 1).
- **Form n8n:**
  - 2 CV diterima dengan `sumber=form`;
  - CV duplikat mendapat pesan "CV ini sudah pernah dikirim.";
  - file `.txt` ditolak di n8n;
  - kandidat tidak pernah melihat skor atau kategori.
- **Folder n8n:**
  - 3 CV diproses satu per satu dengan `sumber=folder` dan dipindah ke
    `diproses/`;
  - PDF rusak masuk ke `gagal/`;
  - berkas di root inbox dan di subfolder yang bukan lowongan dilewati, dan
    alasannya tercatat di log eksekusi.
- **DingTalk sungguhan:** 6 pesan (1 Shortlist, 3 Perlu ditinjau, 1 Tidak
  lolos bertanda ambang batas, 1 gagal diproses), semuanya tercatat `ok` di
  `jejak_langkah`. Perbaikan judul pesan setelahnya hanya diuji dengan server
  palsu.

**Keamanan `/inbox/pindah`:** 46 test.

- Yang ditolak:
  - nama berkas dengan `../`, `..\`, path absolut, subfolder, berkas
    tersembunyi, bukan `.pdf`, atau byte null;
  - id lowongan dengan `../`, `..`, garis miring, huruf besar, spasi, atau
    `diproses`/`gagal`;
  - id lowongan yang tidak ada di database;
  - permintaan tanpa API key.
- Test juga memastikan berkas di luar folder lowongan tetap utuh.

**Kebocoran data pribadi:**

- **Database:** dari 18 nilai pribadi yang terdeteksi pada 5 kandidat (5 nama,
  5 email, 5 telepon, 2 alamat, 1 tanggal lahir), 0 muncul di teks tersamar
  yang dikirim ke LLM.
- **Batasan pemeriksaan ini:** data pribadi yang tidak terdeteksi regex juga
  tidak bisa diperiksa dengan cara ini. Persentasenya tidak diukur.
- **Test otomatis:**
  - prompt ekstraksi dan penilaian tidak memuat data pribadi;
  - CSV tanpa kontak;
  - pesan DingTalk tanpa email, telepon, alamat, maupun LinkedIn, untuk CV yang
    memuat semuanya.

## 7. Keterbatasan dan langkah berikutnya

- **Sampel kecil:** hanya 5 CV, satu penilai referensi, dan bukan HR (PRD 8).
  Kecocokan kategori 3/5 tidak boleh dibaca sebagai akurasi.
- **Belum ada PDF hasil pindai:** PDF tanpa teks hanya dideteksi lalu ditolak
  dengan "perlu OCR". OCR Tesseract ada di rencana PRD (bagian 4) tetapi belum
  dibuat, dan tidak ada CV hasil pindai di sampel.
- **Hanya lokal, tanpa login:** dashboard dan form berjalan di `127.0.0.1`.
  Dashboard bisa dibuka siapa pun yang punya akses ke mesin itu. Deploy
  produksi butuh login, HTTPS, dan hak akses.
- **Satu lowongan:** hanya Junior Architect yang kriterianya sudah divalidasi.
  Lowongan baru wajib divalidasi dengan beberapa CV contoh dulu (README).
- **Variasi LLM tetap ada:** label stabil dalam 3 run, tetapi run langsung
  menunjukkan satu label bisa berubah kalau hasil ekstraksi sedikit berbeda.
  Tanda ambang batas memitigasi ini, tetapi tidak menghilangkannya.
- **Kuota gratis:** batas laju Groq mendominasi waktu proses. Kapasitas harian
  belum diukur.
- **Langkah berikutnya:**
  - validasi dengan data HR yang lebih besar, berisi keputusan HR yang
    sesungguhnya, untuk mengevaluasi definisi `relevan`, ambang 24 bulan, dan
    ambang 70/50;
  - uji CV hasil pindai (OCR);
  - mengukur waktu end-to-end dan kapasitas harian pada run langsung.
