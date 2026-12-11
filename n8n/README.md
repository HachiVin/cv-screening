# Workflow n8n

n8n 2.48.7 (image dikunci di docker-compose.yml) berjalan di http://127.0.0.1:5679 (service `n8n` di docker-compose).

| File | Workflow | Pemicu |
| --- | --- | --- |
| `workflows/intake_form.json` | Intake Form | Form Trigger, http://127.0.0.1:5679/form/lamaran-cv |
| `workflows/retensi_harian.json` | Retensi Harian | Schedule Trigger sekali sehari pukul 02.00 WIB, `POST /retensi/jalankan`. Tidak menghapus apa pun bila `RETENSI_HARI` kosong |
| `workflows/intake_folder.json` | Intake Folder | Schedule Trigger tiap menit, membaca `data/inbox/<id_lowongan>/*.pdf` dan `*.docx` |

Semuanya memanggil app lewat jaringan internal compose (`http://app:8000`).

## Folder inbox (simulasi ekspor JobStreet)

```
data/inbox/
  junior_architect/          <- nama subfolder = id lowongan (criteria/junior_architect.json)
    CV baru.pdf              <- diproses (juga .docx)
    diproses/                <- berhasil, atau sudah pernah dikirim
    gagal/                   <- gagal diproses
```

- Nama subfolder dikirim ke `/ingest` sebagai `lowongan_id`.
- Berkas yang sudah masuk antrean app (202) tetap di inbox sampai selesai diproses,
  lalu **dipindah oleh worker app** ke `diproses/` atau `gagal/`. Selama itu n8n
  tidak mengirimnya lagi: `GET /inbox/lowongan` mengembalikan `dalam_antrean`, dan
  berkas itu dicatat di node "Dilewati (lihat alasan)".
- CV yang ada langsung di root `data/inbox/`, atau di subfolder yang bukan id
  lowongan di database, **tidak diproses**. Berkasnya dibiarkan, dan alasannya
  tercatat di log eksekusi n8n (node "Dilewati (lihat alasan)").
- `data/inbox/` ada di `.gitignore`.

## Menambah lowongan baru

1. Tulis kriteria di `criteria/<id_lowongan>.json`, dengan struktur yang sama
   seperti `criteria/junior_architect.json`. Id hanya huruf kecil, angka, `_`, dan
   `-`, dan tidak boleh `diproses` atau `gagal`.
2. **Validasi kriteria dengan beberapa CV contoh sebelum dipakai.** Jalankan
   `python -m screening.stability <pdf...> --criteria criteria/<id_lowongan>.json --out data/samples/_validasi_<id_lowongan>`
   pada CV yang hasil seharusnya sudah diketahui HR, lalu periksa gerbang, skor,
   kategori, tanda, dan kestabilan label antar-run bersama HR. Kriteria role baru
   tidak boleh dipakai untuk kandidat sungguhan tanpa langkah ini.
3. Restart app (`docker compose restart app`). App memuat semua `criteria/*.json`
   ke tabel `lowongan` saat start.
4. Buat subfolder `data/inbox/<id_lowongan>/`. `diproses/` dan `gagal/` dibuat
   otomatis saat berkas pertama dipindah.
5. Untuk intake lewat form: tambah pilihan lowongan di Form Trigger (field
   `lowongan`) dan pemetaan nama → id di node "Siapkan kiriman"
   (`VACANCIES`), lalu jalankan `python n8n/import_workflows.py`.

## Credential

File workflow hanya menyimpan **nama** credential (`cv-screening-api`), tanpa ID,
karena ID credential berbeda di setiap instalasi n8n. API key tidak pernah ditulis
di file workflow.

1. Buat credential di UI n8n: *Overview → Create → Credential → Header Auth*.
   - Name: `cv-screening-api`
   - Header Name: `X-API-Key`
   - Value: isi `INGEST_API_KEY` dari `.env`
2. Import dan publish:

   ```powershell
   python n8n/import_workflows.py
   ```

   Script ini mencari ID credential dengan nama dan tipe yang sama di n8n lokal,
   menyisipkannya ke salinan sementara, meng-import, mem-publish, lalu me-restart
   n8n. File di repo tidak diubah.

Bila workflow di-import dengan cara lain (mis. `n8n import:workflow` atau menu
Import di UI), credential harus **dipilih ulang** di setiap node HTTP Request
(`Kirim ke /ingest`, `Daftar lowongan`, `Pindah ke diproses`, `Pindah ke gagal`)
sebelum Publish.

Setelah mengubah file workflow (mis. batch E: antrean), import ulang dengan
`python n8n/import_workflows.py`.

## Catatan versi n8n 2.x

- Execute Command dan Local File Trigger dimatikan secara default
  (`NODES_EXCLUDE`) dan sengaja tidak diaktifkan. Pemindahan berkas folder
  dilakukan app lewat `POST /inbox/pindah` (API key; id lowongan harus sah dan ada
  di database; hanya nama berkas `.pdf` atau `.docx` di dalam `inbox/<id_lowongan>/`; tujuan
  hanya `diproses`/`gagal`). Daftar lowongan yang sah diambil dari
  `GET /inbox/lowongan`.
- Read/Write Files from Disk hanya boleh mengakses `~/.n8n-files`, jadi
  `data/inbox` dipasang ke `/home/node/.n8n-files/inbox`. Node dipakai versi 1,
  karena versi 1.1 menganggap folder kosong sebagai error.
- Form Trigger 2.2+: path form ada di `options.path`, bukan `path`.
- Pilihan lowongan memakai radio karena teks "Select an option ..." pada
  dropdown tertanam di template n8n. Pesan validasi bawaan n8n ("This field is
  required", "Problem submitting response") juga tidak bisa diubah tanpa
  menambal n8n.

## Perilaku

Sejak batch E, `/ingest` hanya memeriksa dan memasukkan CV ke antrean app (202);
pemrosesan dilakukan worker app. n8n mengirim setiap berkas **sekali**.

- Form: pesan ke kandidat hanya "CV sudah diterima." (202), "CV ini sudah pernah
  dikirim." (409), pesan berkas tidak terbaca (422: format bukan PDF/DOCX), atau
  pesan umum bila gagal. Skor dan kategori tidak pernah ditampilkan. PDF yang
  rusak baru ketahuan di worker: kandidat sudah melihat "CV sudah diterima", HR
  mendapat notifikasi gagal.
- Folder: berkas dikirim satu per satu.
  - 202: selesai di n8n; worker memindah berkas setelah CV selesai diproses.
  - 409 berstatus `selesai` (berkas lain dengan isi sama yang sudah diproses):
    dipindah n8n ke `diproses/`.
  - 409 berstatus `antre`/`sedang diproses`, atau 5xx/timeout: dibiarkan di inbox,
    dicoba lagi menit berikutnya.
  - 4xx lain (mis. 422 format tidak didukung): dipindah n8n ke `gagal/`.
- 429 (kuota LLM) tidak lagi sampai ke n8n: CV kembali ke antrean app sesuai
  `Retry-After`, dan notifikasi "gagal" baru dikirim bila gagal permanen
  (`MAKS_PERCOBAAN`). Logika coba ulang 429 di n8n sudah dihapus.
- Timeout HTTP ke `/ingest` 60 detik (hanya pemeriksaan dan antrean).
