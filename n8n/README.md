# Workflow n8n

n8n 2.48 berjalan di http://127.0.0.1:5679 (service `n8n` di docker-compose).

| File | Workflow | Pemicu |
| --- | --- | --- |
| `workflows/intake_form.json` | Intake Form | Form Trigger, http://127.0.0.1:5679/form/lamaran-cv |
| `workflows/intake_folder.json` | Intake Folder | Schedule Trigger tiap menit, membaca `data/inbox/*.pdf` |

Keduanya memanggil app lewat jaringan internal compose (`http://app:8000`).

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
(`Kirim ke /ingest`, `Pindah ke diproses`, `Pindah ke gagal`) sebelum Publish.

## Catatan versi n8n 2.x

- Execute Command dan Local File Trigger dimatikan secara default
  (`NODES_EXCLUDE`) dan sengaja tidak diaktifkan. Pemindahan berkas folder
  dilakukan app lewat `POST /inbox/pindah` (API key, hanya nama berkas `.pdf` di
  dalam inbox, tujuan hanya `diproses`/`gagal`).
- Read/Write Files from Disk hanya boleh mengakses `~/.n8n-files`, jadi
  `data/inbox` dipasang ke `/home/node/.n8n-files/inbox`. Node dipakai versi 1,
  karena versi 1.1 menganggap folder kosong sebagai error.
- Form Trigger 2.2+: path form ada di `options.path`, bukan `path`.
- Pilihan lowongan memakai radio karena teks "Select an option ..." pada
  dropdown tertanam di template n8n. Pesan validasi bawaan n8n ("This field is
  required", "Problem submitting response") juga tidak bisa diubah tanpa
  menambal n8n.

## Perilaku

- Form: pesan ke kandidat hanya "CV sudah diterima.", "CV ini sudah pernah
  dikirim.", atau pesan umum bila gagal. Skor dan kategori tidak pernah
  ditampilkan.
- Folder: berkas diproses satu per satu. 200, atau 409 yang statusnya
  `selesai`, dipindah ke `diproses/`. Error lain dipindah ke `gagal/`. 409 yang
  statusnya `diproses` (sedang dikerjakan run lain) dibiarkan di inbox.
- 429: tunggu sesuai `Retry-After` (maks. 60 detik), coba lagi maksimal 2 kali.
- Timeout HTTP ke `/ingest` 300 detik, lebih lama dari `PIPELINE_TIMEOUT` (240).
