# PRD — CV Screening Otomatis (Proof of Concept)

Dokumen ini menentukan apa yang dibangun dan apa yang sengaja tidak. Konteks:
technical test AI Specialist, Allure Industries. Waktu pengerjaan 3 hari.

## 1. Masalah

Seleksi CV dilakukan manual oleh HR: lambat, mahal, dan rentan bias. Volume
rekrutmen sedang tinggi karena perusahaan tumbuh. Sistem ini mengotomatiskan
seleksi awal sampai daftar kandidat siap wawancara, dengan intervensi manusia
seminimal mungkin dan setiap keputusan bisa dijelaskan.

## 2. Ruang lingkup PoC

Masuk:
- Intake CV dari dua sumber lewat n8n: form lamaran dan folder (simulasi ekspor
  JobStreet). Satu pipeline untuk semua sumber.
- Baca CV (PDF atau DOCX), samarkan data pribadi, ekstraksi terstruktur, saring, nilai,
  ranking, kategori, alasan, dan tanda konfirmasi.
- Dashboard web (FastAPI + HTML) dan ekspor CSV, dengan login lewat form /login
  (satu akun HR dari DASHBOARD_USER dan DASHBOARD_PASSWORD di .env). Sesi cookie
  ditandatangani SESSION_SECRET: HttpOnly, SameSite=Strict, kedaluwarsa 8 jam.
  Setelah login kembali ke halaman yang diminta (hanya path relatif). Logout lewat
  POST. 5 kali gagal dalam 15 menit per IP + username = dikunci sementara; pesan
  gagal tetap umum. Semua form POST membawa token CSRF. Bila salah satu variabel
  kosong, dashboard menjawab 503 dan tidak pernah terbuka tanpa login.
  /ingest tetap memakai API key; /health terbuka.
- Notifikasi per kandidat ke grup DingTalk HR (custom robot webhook, keamanan
  Additional Signature):
  - Dikirim untuk Shortlist, Perlu ditinjau, Tidak lolos yang bertanda
    "gerbang di ambang batas", dan CV yang gagal diproses. Tidak lolos biasa
    tidak dikirim.
  - Bentuk: actionCard dengan satu tombol "Buka di dashboard" ke halaman detail;
    bila actionCard ditolak, markdown yang sama dengan tautan biasa.
  - Isi (bahasa HR, dari data dan fungsi yang sama dengan dashboard): judul
    "<Kategori> · <Nama> · Skor <49,9>", lowongan, profil 3 butir pendek
    (pengalaman, posisi terakhir, pendidikan tertinggi), "Kenapa <kategori>" berupa
    satu frasa pendek dari alasan kategori, maks. 3 butir "Perlu dikonfirmasi"
    (lalu "+N lainnya"; tanpa konfirmasi rutin), dan saran tindakan (sama dengan
    dashboard). Tidak memuat pertanyaan wawancara (hanya di dashboard dan CSV).
    Tanpa email, telepon, alamat, maupun tautan pribadi.
  - Gagal diproses: maksimal 1 pesan per kandidat. Kuota LLM (429) bukan
    kegagalan: CV dikembalikan ke antrean dengan jeda sesuai Retry-After, dan baru
    dinotifikasi bila gagal permanen setelah `MAKS_PERCOBAAN` (bawaan 5) percobaan.
    Aturan ini diputuskan app, bukan n8n (sejak batch E). Kegagalan lain (PDF
    rusak, timeout, permintaan terlalu besar/413, error lain) langsung
    dinotifikasi.
  - Kegagalan kirim tidak menggagalkan pemrosesan CV: dicoba ulang 1 kali,
    hasilnya dicatat di jejak langkah. Maksimal 20 pesan per menit per robot.
- Satu lowongan: Junior Architect (dari Vacancy Detail.pdf).

Tidak masuk (disebut di presentasi sebagai pengembangan):
- Intake dari email (sumber A) dan API resmi job portal.
- Scraping job portal: sengaja ditolak (melanggar ketentuan portal, data
  pribadi tanpa jalur resmi).
- Hak akses per peran dan akun per pengguna, HTTPS/deploy produksi,
  multi-lowongan paralel.

## 3. Alur

```
Form / Folder ─► n8n ─► POST /ingest (cek, simpan ke antrean, 202) ─► worker:
1 baca PDF/DOCX ─► 2 samarkan data pribadi ─► 3 ekstraksi (LLM)
─► 4 rapikan & hitung (kode) ─► 5 saring & nilai ─► 6 ranking & kategori (kode)
─► 7 simpan & dashboard ─► 8 notifikasi DingTalk
```

Antrean (sejak batch E). `/ingest` hanya memeriksa API key, format berkas (PDF/DOCX
dari isi berkas), lowongan, dan duplikat secara langsung (401/422/404/409). Setelah
lolos, berkas disimpan di antrean Postgres (`pribadi.antrean`, karena memuat CV asli
dan nama file), kandidat berstatus `antre`, dan jawabannya 202 + id kandidat.
- Worker (thread di app, sebanyak `WORKER_COUNT`, bawaan 1 karena kuota Groq gratis)
  mengambil CV dengan `SELECT ... FOR UPDATE SKIP LOCKED`, jadi dua worker tidak
  pernah mengambil CV yang sama. Status: `antre` → `sedang diproses` → `selesai` |
  `gagal`.
- Hasil disimpan dan CV dikeluarkan dari antrean dalam satu transaksi, jadi CV yang
  sudah selesai tidak diproses ulang. Berkas di antrean dihapus begitu CV selesai
  atau gagal permanen.
- Antrean tidak hilang saat restart. Saat app start, CV `sedang diproses` yang
  diambil lebih lama dari `PIPELINE_TIMEOUT` + 60 detik dikembalikan ke antrean.
- Status satu kandidat: `GET /kandidat/{id}/status` (API key). Dashboard menampilkan
  tabel "Dalam antrean / sedang diproses".
- CV dari folder dipindah ke `diproses/` atau `gagal/` oleh worker setelah CV selesai
  diproses, bukan oleh n8n.
- Format berkas yang rusak (mis. PDF korup) baru ketahuan di worker: CV gagal dan HR
  dinotifikasi.

Pengatur laju bersama (sejak batch E). Semua worker memakai satu pengatur laju berupa
ember token (token bucket) untuk token (`GROQ_TPM`, bawaan 8000) dan permintaan
(`GROQ_RPM`, bawaan 30): ember penuh berisi batas per menit dan terisi ulang terus,
TPM/60 token per detik.
- Sumber angka bawaan: tabel batas `openai/gpt-oss-20b` di
  console.groq.com/docs/rate-limits (30 RPM, 8K TPM, 1K RPD, 200K TPD; dibaca
  2026-12-11). Angka ini cocok dengan yang terukur di EVALUASI 5: panggilan 3–5 ribu
  token kena 429 setelah sekitar dua panggilan per menit. Batas sebenarnya per
  organisasi ada di pengaturan akun Groq; ubah `.env` bila berbeda.
- Model ember, bukan jendela geser 60 detik: jeda 429 yang terukur (21–31 detik
  setelah panggilan ±4.500 token) cocok dengan isi ulang kontinu, sedangkan jendela
  60 detik hanya memuat satu panggilan sebesar itu per menit dan memotong throughput
  setengahnya (terukur di load test, bagian 8).
- Sebelum memanggil Groq, worker memesan perkiraan token (panjang prompt / 3,5 +
  2.500 token jawaban), dikoreksi rasio token sebenarnya/perkiraan dari jawaban
  sebelumnya, ditambah 15%. Tanpa kelebihan 15%, perkiraan yang sedikit kurang
  membuat app mengirim tepat saat kuota Groq belum cukup, lalu 429 mengulang
  seluruh CV (load test: 20 kali antre ulang untuk 6 CV). Setelah jawaban datang,
  selisih pesanan dan token sebenarnya dikembalikan ke ember.
- Bila Groq tetap menjawab 429, semua worker berhenti memanggil sampai Retry-After
  lewat, dan CV itu dikembalikan ke antrean (tidak ditunggu di dalam worker). Jeda
  pengatur laju yang melewati batas waktu CV juga mengembalikan CV ke antrean.
- Jeda pengatur laju dan 429 tercatat di kolom `jeda_429_detik` jejak langkah.
- Batas: pengatur laju hanya berlaku di satu proses app. Worker di beberapa proses
  atau mesin memerlukan pengatur laju di tempat bersama (pengembangan).

Langkah 0, sekali per lowongan: kriteria lowongan disimpan sebagai data
terstruktur (bagian 5). Di PoC ditulis tangan dan disetujui pengguna; LLM yang
membuat draf kriteria dari deskripsi lowongan adalah pengembangan.

## 4. Komponen

| Tahap | Pilihan | Catatan |
| --- | --- | --- |
| Baca PDF | PyMuPDF, teks per blok diurutkan per kolom | OCR Tesseract (eng+ind, 300 dpi) hanya untuk halaman tanpa lapisan teks atau dengan < 20 karakter. CV seperti itu diberi tanda "dibaca lewat OCR, perlu dicek (halaman …)" yang tampil di dashboard, CSV, dan DingTalk; waktu OCR per halaman dicatat di jejak `baca_pdf`. Bila OCR tidak tersedia atau tetap tanpa teks, CV ditolak (422) |
| Baca DOCX | python-docx: header, paragraf dan tabel sesuai urutan dokumen (termasuk kotak teks), footer | Format dikenali dari isi berkas. `.doc` lama dan format lain ditolak (422) |
| Samarkan data pribadi | Regex (email, HP, tanggal lahir, alamat) + nama dari baris teratas, lalu nama dicari ulang di seluruh teks | Data asli di tabel terpisah |
| Ekstraksi | Groq `openai/gpt-oss-20b`, output JSON divalidasi Pydantic | Teks yang dikirim sudah disamarkan |
| Relevansi pengalaman | LLM memberi label per pekerjaan + kutipan bukti | Diperiksa silang dengan embedding (bagian 6.2) |
| Embedding | `intfloat/multilingual-e5-small` | Prefix `query: ` / `passage: ` |
| Penilaian kompetensi | LLM dengan rubrik, kutipan wajib ada di teks CV | Kutipan dicek oleh kode |
| Gerbang, skor, kategori | Kode Python | Tidak pernah oleh LLM |
| Penyimpanan | PostgreSQL | Jejak setiap langkah dicatat |
| Orkestrasi | n8n self-hosted | Form Trigger + pemantau folder |
| Notifikasi | DingTalk custom robot (webhook) | Cadangan bila DingTalk tidak bisa dipakai: Telegram (tidak dibuat di PoC) |

Semua layanan gratis; tidak ada layanan yang meminta metode pembayaran.

## 5. Kriteria lowongan: Junior Architect

### 5.1 Syarat gugur (gerbang)

| Gerbang | Lolos | Perlu ditinjau | Gugur |
| --- | --- | --- | --- |
| Jurusan | Arsitektur, desain interior, atau bidang terkait | — | Tidak terkait, kecuali kena aturan kompensasi |
| Pengalaman design & build | Pengalaman berlabel `relevan` ≥ 24 bulan | `relevan` < 24 bulan tetapi `relevan` + `sebagian` ≥ 24 bulan | Total di bawah itu |

Bidang terkait: teknik sipil, bangunan (termasuk SMK Teknik Gambar Bangunan), konstruksi, lanskap, planologi. Desain umum (DKV, desain produk) tidak termasuk.

Aturan kompensasi: jurusan tidak terkait tetapi pengalaman `relevan` ≥ 48
bulan → Perlu ditinjau, bukan gugur.

Status pendidikan (lulus, masih kuliah, perkiraan lulus) tidak memengaruhi
gerbang maupun skor. Hanya menjadi tanda untuk dikonfirmasi saat wawancara.

### 5.2 Skor 0–100

| Komponen | Bobot | Cara hitung |
| --- | --- | --- |
| Pengalaman relevan | 45% | min(bulan_efektif / 48, 1) × 100; bulan_efektif = bulan `relevan` + 0,5 × bulan `sebagian` |
| Kompetensi sesuai tanggung jawab | 25% | 5 kompetensi × nilai 0/1/2 dari rubrik, dibagi 10, × 100 |
| Tools | 20% | Per tool (AutoCAD 30, SketchUp 30, Revit 40): bobot × 100% bila disebut di pengalaman kerja/proyek, × 50% bila hanya di daftar skill, 0 bila tidak disebut (sejak v2) |
| Kesesuaian pendidikan | 10% | Arsitektur/interior 100, bidang terkait 60, lainnya 0 |

Lima kompetensi: gambar teknis; pemodelan/visualisasi; perencanaan dan
monitoring proyek dari awal sampai akhir; kerja dengan supplier/material;
building code dan regulasi.

Rubrik per kompetensi: 0 = tidak ada bukti; 1 = disebut tanpa contoh kerja;
2 = ada contoh konkret dalam riwayat kerja. Nilai > 0 wajib menyertakan
kutipan yang ditemukan di teks CV (setelah normalisasi spasi dan huruf). Kutipan
tidak ditemukan → nilai kompetensi itu menjadi 0 dan dicatat. Sejak prompt
penilaian assess-v4, kutipan wajib disalin PERSIS dari CV dalam bahasa aslinya:
tidak diterjemahkan, tidak diringkas, tidak ada kata yang dihilangkan atau
ditambah. Prompt ekstraksi tidak berubah (extract-v3).

Coba ulang kutipan (sejak versi penilaian v2.2). Bila kutipan kompetensi (nilai > 0)
atau kutipan label pekerjaan tidak ditemukan, LLM diminta SEKALI lagi hanya untuk item
itu (prompt kutipan-ulang-v1): kutipan yang gagal dan bagian CV yang relevan (baris
yang paling banyak berbagi kata dengan kutipan itu, ±3 baris) dikirim, dan LLM diminta
menyalin PERSIS. Nilai dan label tidak boleh berubah; yang diulang hanya kutipannya.
Kutipan baru diperiksa dengan aturan yang sama (normalisasi spasi/huruf, tanda baca
dan elipsis di ujung), tanpa pencocokan longgar. Ditemukan → diterima; tidak → nilai
kompetensi 0 seperti sebelumnya. Percobaan ulang dicatat di jejak langkah
(`kutipan_ulang`: ok/gagal/cache, token) dan disimpan di cache penilaian, sehingga
tidak diulang untuk item yang sama. Kegagalan LLM saat percobaan ulang (mis. 429)
tidak menggagalkan CV: nilainya tetap 0 dan percobaan itu tidak di-cache.

Tools (sejak versi penilaian v2) dinilai dari bukti pemakaian, dihitung oleh
kode dari teks CV yang sudah disamarkan, tanpa LLM. Bagian CV dikenali dari
judul bagian (mis. Experience, Work Experience, Project, Pengalaman, Riwayat
karier vs Skills, Keahlian, Profile, Education). Sebutan di bawah judul
pengalaman kerja/proyek = "di pengalaman kerja"; di tempat lain (daftar skill,
keahlian, profil/ringkasan, sebelum judul pertama) = "hanya di daftar skill".
Variasi penulisan dinormalisasi (Sketch Up/SketchUp, Auto CAD/AutoCAD, Revit
Architecture/Revit, dsb.). Dashboard menampilkan sumber bukti per tool.
v1: tools bernilai penuh bila disebut di mana pun.

Soft skill ("visionary", "creative", dst.) tidak dinilai dari CV; masuk daftar
konfirmasi wawancara. "Available join ASAP" tidak bisa dinilai dari CV; selalu
menjadi tanda konfirmasi.

Bobot, ambang, dan daftar kompetensi disimpan per lowongan dan bisa diubah HR.

### 5.3 Kategori

- Shortlist: semua gerbang Lolos dan skor ≥ 70.
- Tidak lolos: ada gerbang Gugur, atau skor < 47,5 (lihat zona ambang).
- Perlu ditinjau: selain itu.

Ambang 70/50 adalah usulan awal; dievaluasi terhadap ranking referensi.

Zona dekat ambang (sejak versi penilaian v2.1). Uji kestabilan menunjukkan variasi
skor antar-run ±2,5 (satu tingkat kompetensi), jadi skor dalam jarak 2,5 dari
ambang dianggap belum pasti. Lebar zona disimpan di kriteria (`zona_ambang`),
hanya dipakai kode penilaian dan tidak ikut kunci cache LLM.
- 47,5 sampai < 50 tanpa gerbang Gugur → Perlu ditinjau (bukan Tidak lolos), dengan
  tanda "skor di dekat ambang bawah". Bila ada gerbang Gugur, tetap Tidak lolos.
- 70 sampai 72,5 → tetap Shortlist, dengan tanda "skor di dekat ambang Shortlist".
- 67,5 sampai < 70 dan semua gerbang Lolos → tetap Perlu ditinjau, dengan tanda
  "hampir Shortlist". (Bila ada gerbang yang belum Lolos, skor 70 pun tidak
  menjadi Shortlist, jadi tanda ini tidak diberikan.)

### 5.4 Tanda (tidak mengubah skor)

- Status pendidikan belum selesai atau "perkiraan lulus".
- Perkiraan lulus sudah lewat: status "perkiraan lulus" dengan tahun lulus < tahun
  proses. Tanda ini MENGGANTIKAN tanda status pendidikan biasa untuk pendidikan itu
  (satu tanda, bukan dua untuk hal yang sama). Pertanyaan: "Apakah Anda sudah
  lulus? Mohon lampirkan ijazah atau surat keterangan lulus." Tidak mengubah skor.
- Kemungkinan overqualified: pengalaman `relevan` > 60 bulan untuk posisi junior.
- Klaim lama pengalaman tidak sesuai riwayat kerja: selisih > 24 bulan.
- Ketersediaan bergabung segera: selalu dikonfirmasi.
- Gerbang di ambang batas: gerbang pengalaman `Gugur`, tetapi akan menjadi
  `Perlu ditinjau` seandainya SATU pekerjaan berlabel `tidak` dinilai `sebagian`.
  Dihitung oleh kode tanpa panggilan LLM; kategori tidak berubah.
- Pengalaman design & build belum terbukti di CV: gerbang pengalaman
  `Perlu ditinjau` (relevan < 24 bulan, relevan + sebagian >= 24 bulan).
  Teks tanda menyebut kedua angka. Skor dan kategori tidak berubah.
- Skor dekat ambang kategori (sejak v2.1, lihat 5.3): "skor di dekat ambang bawah
  (<skor>; variasi terukur ±2,5)", "skor di dekat ambang Shortlist (...)", atau
  "hampir Shortlist (...)". Tanda ini tidak mengubah skor; kategori zona bawah
  diatur di 5.3.

Pertanyaan wawancara yang disarankan dibuat oleh kode dari TEMPLATE per jenis
tanda, tanpa LLM, dan menyebut jabatan serta perusahaan terkait bila tanda itu
menunjuk satu pekerjaan. Template tersedia untuk: design & build belum terbukti,
gerbang di ambang batas, skor dekat ambang kategori (meminta contoh konkret untuk
maks. 2 kompetensi bernilai terendah), klaim tidak sesuai, tanggal proyek di luar periode,
kutipan tidak ditemukan, status pendidikan, perkiraan lulus sudah lewat, periode
hanya tahun, dan
ketersediaan bergabung. Pertanyaan tampil di halaman detail dan kolom CSV
`pertanyaan_wawancara`. Notifikasi DingTalk tidak memuat pertanyaan wawancara;
pertanyaan hanya tampil di dashboard dan CSV.
Pertanyaan tidak mengubah skor atau kategori.

## 6. Aturan perhitungan

### 6.1 Lama pengalaman
- "Present", "Saat ini", dan sejenisnya dihitung sampai tanggal CV diproses.
- Periode yang tumpang tindih digabung sebelum dijumlahkan. Satu bulan kalender hanya dihitung sekali, mengikuti label tertinggi di bulan itu (relevan > sebagian > tidak).
- Bulan tanpa tanggal mulai atau selesai yang jelas tidak dihitung, dan dicatat.

### 6.2 Relevansi pengalaman
- LLM memberi label tiap pekerjaan: `relevan` (design & build: desain sampai
  pembangunan atau supervisi), `sebagian` (drafting, visualisasi, atau desain
  tanpa keterlibatan pembangunan), `tidak` (di luar keduanya), dengan kutipan.
- Pemeriksaan silang: kemiripan embedding deskripsi kerja dengan tanggung jawab
  lowongan. Sudah diuji pada 5 CV: nilainya menumpuk di 0,80–0,87 dan tidak
  membedakan label, sehingga hanya ditampilkan sebagai informasi dan tidak
  dipakai untuk keputusan (tidak ada tanda, tidak memengaruhi skor).

## 7. Data pribadi dan etika

- Nama, email, HP, alamat, dan tanggal lahir disamarkan sebelum teks keluar ke
  LLM. Data asli disimpan terpisah dan hanya tampil di dashboard HR.
- CV asli dari semua jalur (form dan folder) disimpan di skema `pribadi`
  (`pribadi.berkas_cv`). Hanya bisa dibuka di balik login (tombol "Lihat CV asli"
  di detail kandidat; berkas dicari dari ID kandidat, bukan dari path kiriman
  pengguna), tidak ditampilkan dalam mode demo, dan ikut terhapus oleh hapus data
  serta retensi.
- Deteksi nama: sebuah baris (di baris teratas, atau berlabel Nama/Name) hanya
  dianggap nama bila lolos validasi: 1–4 kata; tiap kata berhuruf awal kapital atau
  seluruhnya kapital (partikel seperti "bin" boleh huruf kecil); tanpa angka; bukan
  judul bagian; dan tanpa kata umum Indonesia/Inggris (yang, dan, di, untuk, the,
  and, of, ...). Kata umum tidak pernah disamarkan sebagai bagian nama. Bila tidak
  ada baris yang lolos, nama tidak ditebak: kandidat diberi tanda "nama tidak
  terdeteksi" (dicek HR), sedangkan email, telepon, tautan, alamat, dan tanggal
  lahir tetap disamarkan. Konsekuensinya, nama yang memuat kata umum tidak
  terdeteksi dan masuk tanda ini.
- Tidak dinilai: usia/tanggal lahir, jenis kelamin, agama, status pernikahan,
  foto, dan nama kampus.
- Kasus ambigu tidak diputuskan otomatis: masuk Perlu ditinjau.
- Audit (halaman /audit, di balik login): per kelompok bahasa CV, sumber
  (form/folder), dan format (pdf/docx): jumlah kandidat, persen per kategori, dan
  rata-rata skor; kesepakatan sistem vs keputusan HR terakhir (persen setuju vs
  diubah, matriks kategori sistem × kategori akhir HR); dan jumlah kandidat per jenis
  tanda. Kelompok dengan kurang dari 10 kandidat diberi peringatan "sampel terlalu
  kecil untuk disimpulkan". Bahasa CV dideteksi kode (langdetect, seed tetap) dari
  teks yang sudah disamarkan, disimpan di `kandidat.bahasa_cv`, dan tidak
  memengaruhi skor. Atribut sensitif (bagian ini) tidak dikumpulkan, tidak ditebak,
  dan tidak diaudit; alasannya tertulis di halaman itu.
- HR bisa menyetujui, menolak, atau mengubah kategori; setiap keputusan HR
  dicatat beserta alasannya.
- CV contoh dari perusahaan tidak di-commit ke repo.
- Hapus data kandidat: HR menghapus dari halaman detail dengan mengetik ulang
  ID kandidat, nama peninjau, dan alasan. Yang dihapus: semua tabel (termasuk
  pribadi.data_pribadi, pribadi.berkas_cv, hasil penilaian, keputusan HR, jejak langkah), cache
  LLM kandidat, dan berkas CV-nya di `data/inbox/<lowongan>/diproses` dan
  `gagal`. Yang tersisa hanya audit tanpa data pribadi: ID kandidat, lowongan,
  waktu, peninjau, alasan, jenis (manual/retensi).
- Mode demo anonim (DEMO_ANONIM=1, bawaan 0), untuk presentasi: dashboard, CSV,
  dan DingTalk menampilkan "Kandidat N" (N dari nama berkas "CV Sample N", selain
  itu "Kandidat #<id>") dan "Perusahaan A, B, ..." per kandidat di semua teks;
  sisa email/telepon/tautan/alamat di teks diganti penanda; panel data pribadi
  disembunyikan ("disembunyikan dalam mode demo"). Hanya tampilan; data di
  database tidak diubah.
- Retensi: RETENSI_HARI di .env. Kosong = nonaktif (masa simpan diputuskan
  HR/legal; tidak ada angka bawaan). Bila diisi, kandidat yang diterima lebih
  dari N hari lalu dihapus dengan cara yang sama, lewat workflow n8n
  "Retensi Harian" (sekali sehari, POST /retensi/jalankan dengan API key).

## 8. Evaluasi

- Ranking referensi (satu penilai, bukan HR):
  peringkat 1 Kandidat 1 (Shortlist), 2 Kandidat 4 (Shortlist),
  3 Kandidat 2 (Shortlist), 4 Kandidat 3 (Perlu ditinjau),
  5 Kandidat 5 (Tidak lolos). Nomor kandidat = nomor berkas CV Sample 1–5.
  Kandidat 1 dan Kandidat 4 sangat dekat; urutan keduanya boleh tertukar.
- Diukur: kecocokan kategori per kandidat, kecocokan urutan, ketepatan
  ekstraksi per kolom (diperiksa manual), jumlah kutipan yang gagal dicek,
  waktu dan token per CV.
- Dengan 5 CV, angka dilaporkan apa adanya dengan n, bukan sebagai akurasi umum.
- Token dan waktu LLM per CV (EVALUASI 7): v1 rata-rata 7.887 token dan 6,4 detik
  (cache pengembangan); v2.2 rata-rata 9.878 token dan 8,8 detik (ekstraksi +
  penilaian + coba ulang kutipan; token dari `jejak_langkah`, waktu dari cache).
  Langkah `kutipan_ulang` dari cache mencatat token panggilan aslinya, sama seperti
  ekstraksi dan penilaian dari cache (status `cache` = bukan pemakaian baru).
- Versi penilaian: setiap skor mencatat versi aturan hitungnya
  (`skor.versi_penilaian`). Hasil tiap versi untuk Kandidat 1–5 disimpan di
  `evaluasi/hasil_vN.json`: skor per komponen, total, kategori, status gerbang,
  bulan per label, dan versi prompt. Tanpa nama, kontak, jabatan, perusahaan,
  atau kutipan. v1 = aturan awal PRD ini. `hasil_v2_tools.json` = v2 hanya
  dengan perubahan tools (jawaban LLM v1 dari cache); `hasil_v2.json` = v2
  dengan prompt penilaian assess-v4; `hasil_v2_1.json` = v2.1 (zona dekat ambang,
  5.3) dari cache assess-v4 yang sama; `hasil_v2_2.json` = v2.2 (coba ulang
  kutipan, 5.2), jawaban penilaian dari cache yang sama, hanya item yang gagal
  memanggil LLM.

- Load test antrean (batch E4, `evaluasi/load_test.json`, `python -m
  screening.loadtest`): 50 CV rekaan, LLM tiruan dengan latensi dan token terukur
  dari panggilan Groq sungguhan, database uji. Hasil:

  | Skenario | Worker | CV/menit | p50 | p95 | Non-LLM per CV |
  |---|---|---|---|---|---|
  | (a) tanpa kuota | 1 | 7,5 | 200 dtk | 383 dtk | 0,20 dtk |
  | (a) tanpa kuota | 2 | 14,8 | 106 dtk | 194 dtk | 0,27 dtk |
  | (a) tanpa kuota | 4 | 27,4 | 59 dtk | 100 dtk | 0,48 dtk |
  | (b) 8K TPM / 30 RPM | 1 | 0,91 | 27 mnt | 52 mnt | 0,19 dtk |
  | (b) 8K TPM / 30 RPM | 2 | 0,91 | 27 mnt | 52 mnt | 0,21 dtk |
  | (b) 8K TPM / 30 RPM | 4 | 0,91 | 27 mnt | 52 mnt | 0,22 dtk |

  Latensi = dari CV dikirim sampai selesai; 50 CV dikirim sekaligus, jadi sebagian
  besar adalah waktu antre. Kesimpulan: dengan Groq gratis, bottleneck-nya kuota
  token (±8.860 token per CV → maksimal 0,90 CV/menit, sudah tercapai dengan 1
  worker); worker tambahan tidak membantu. Tanpa kuota, bottleneck-nya latensi LLM
  dan throughput naik hampir linier dengan worker. Waktu non-LLM (hampir seluruhnya
  embedding e5) di bawah 7% waktu LLM. Tidak ada CV gagal atau diproses ganda.
  Batas uji: latensi LLM tiruan tetap (Groq bisa melambat saat paralel), CV rekaan
  satu halaman tanpa OCR.

## 9. Keterbatasan yang diketahui

- Groq free tier: batas token per menit dan per hari. Pengatur laju app hanya
  memodelkan batas per menit; batas harian tidak dimodelkan (juga tidak di load
  test), dan pengatur laju hanya berlaku di satu proses app.
- Kestabilan versi penilaian v2.x tidak diukur dengan beberapa run; OCR hanya
  diuji pada PDF gambar buatan, bukan pindaian sungguhan (EVALUASI).
- Regex bisa melewatkan nama yang muncul tanpa pola jelas.
- Spasi rusak di PDF (mis. "JU NI OR") berasal dari file; ditangani di tahap LLM.
- Folder sebagai simulasi ekspor JobStreet, bukan integrasi API resmi.
- Ranking referensi dari satu penilai.
