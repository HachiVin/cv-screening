# CV Screening — aturan project

Baca `PRD.md` sebelum mengerjakan apa pun. Kalau permintaan bertentangan dengan
PRD, sebutkan dan minta kejelasan. Jangan menebak.

## Apa ini

Proof of Concept seleksi CV otomatis: CV masuk lewat n8n, dibaca, data pribadi
disamarkan, diekstraksi oleh LLM, lalu disaring dan dinilai oleh kode, dan
hasilnya tampil di dashboard serta dikirim ke DingTalk.

## Struktur

```
screening/
  config.py        baca .env
  db.py            koneksi Postgres, pencatatan jejak langkah
  pdf_reader.py    PyMuPDF per blok + OCR cadangan
  pii.py           penyamaran data pribadi
  extract.py       ekstraksi LLM -> Pydantic
  schema.py        model Pydantic
  experience.py    gabung periode, hitung bulan per label
  scoring.py       gerbang, skor, kategori, tanda
  embed.py         embedding e5 untuk pemeriksaan silang
  notify.py        DingTalk webhook
app/
  main.py          FastAPI: /ingest, dashboard, ekspor
  templates/       Jinja2
criteria/          kriteria lowongan (JSON)
sql/schema.sql
n8n/workflows/     ekspor workflow tanpa kredensial
tests/
data/samples/      CV contoh (di-.gitignore, jangan di-commit)
```

## Perintah

```powershell
docker compose up -d          # postgres, n8n, app
pytest
ruff check .
```

## Aturan kode

- Python 3.12, type hint di setiap fungsi publik
- Nama fungsi/variabel bahasa Inggris; komentar dan docstring bahasa Indonesia
- Fungsi maksimal sekitar 40 baris
- Setiap keluaran LLM divalidasi Pydantic; jangan parse JSON manual
- Gerbang, skor, ranking, dan kategori hanya dihitung oleh kode, tidak oleh LLM
- Kutipan bukti dari LLM selalu dicek ada di teks CV
- Satu perubahan, satu test

## Yang tidak boleh diubah tanpa izin

- `PRD.md` — hanya pengguna yang mengubahnya
- Bobot, ambang, dan aturan gerbang di PRD bagian 5
- Daftar atribut yang tidak boleh dinilai (PRD bagian 7)

## Keamanan dan biaya

- Semua kunci dan webhook dari `.env`; `.env` di `.gitignore`, hanya
  `.env.example` yang di-commit
- Teks yang dikirim ke LLM harus sudah disamarkan; ada test untuk ini
- CV contoh tidak pernah di-commit
- Hanya layanan gratis; jangan menambah layanan yang meminta metode pembayaran
- Jangan push; pengguna yang push

## Cara kerja

Kerjakan satu tahap, laporkan, lalu berhenti. Jangan melanjutkan ke tahap
berikutnya tanpa diminta.
