-- Skema database CV screening (PRD bagian 3, 4, 7).
-- Dijalankan otomatis oleh container Postgres saat volume masih kosong, dan aman
-- dijalankan ulang (IF NOT EXISTS).
--
-- Data pribadi asli hanya ada di skema `pribadi`. Tabel lain hanya menyimpan teks
-- tersamar dan hasil turunannya. Nama file CV juga dianggap data pribadi (sering
-- memuat nama kandidat), jadi ikut disimpan di skema `pribadi`.

CREATE SCHEMA IF NOT EXISTS pribadi;

-- Kriteria lowongan (isi criteria/*.json), dimuat app saat start.
CREATE TABLE IF NOT EXISTS lowongan (
    id            text PRIMARY KEY,                 -- nama file kriteria, mis. junior_architect
    nama          text NOT NULL,
    kriteria      json NOT NULL,                    -- json (bukan jsonb): urutan kunci dipertahankan untuk prompt
    diperbarui    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS kandidat (
    id            bigserial PRIMARY KEY,
    lowongan_id   text NOT NULL REFERENCES lowongan(id),
    sumber        text NOT NULL CHECK (sumber IN ('form', 'folder')),
    file_sha256   text NOT NULL,
    diterima_pada timestamptz NOT NULL DEFAULT now(),
    status        text NOT NULL DEFAULT 'antre'
                  CHECK (status IN ('antre', 'sedang diproses', 'selesai', 'gagal')),
    error         text,
    UNIQUE (lowongan_id, file_sha256)
);

-- Data pribadi asli: TERPISAH dari hasil penilaian, hanya untuk tampilan HR.
CREATE TABLE IF NOT EXISTS pribadi.data_pribadi (
    kandidat_id   bigint PRIMARY KEY REFERENCES kandidat(id) ON DELETE CASCADE,
    nama_file     text,
    nama          jsonb NOT NULL DEFAULT '[]',
    email         jsonb NOT NULL DEFAULT '[]',
    telepon       jsonb NOT NULL DEFAULT '[]',
    tanggal_lahir jsonb NOT NULL DEFAULT '[]',
    alamat        jsonb NOT NULL DEFAULT '[]',
    link          jsonb NOT NULL DEFAULT '[]',
    disimpan_pada timestamptz NOT NULL DEFAULT now()
);

-- Hasil baca PDF (tersamar) dan ekstraksi LLM.
CREATE TABLE IF NOT EXISTS ekstraksi (
    kandidat_id     bigint PRIMARY KEY REFERENCES kandidat(id) ON DELETE CASCADE,
    teks_tersamar   text NOT NULL,
    halaman         int NOT NULL,
    layout          text NOT NULL,
    perlu_ocr       boolean NOT NULL,
    model           text NOT NULL,
    prompt_version  text NOT NULL,
    data            jsonb NOT NULL,
    kutipan_gagal   jsonb NOT NULL DEFAULT '[]'
);

-- Hasil penilaian LLM (label relevansi + rubrik) dan pemeriksaan silang embedding.
CREATE TABLE IF NOT EXISTS penilaian (
    kandidat_id     bigint PRIMARY KEY REFERENCES kandidat(id) ON DELETE CASCADE,
    model           text NOT NULL,
    prompt_version  text NOT NULL,
    label           jsonb NOT NULL,
    kompetensi      jsonb NOT NULL,
    jawaban_llm     jsonb,
    tanda           jsonb NOT NULL DEFAULT '[]',
    kemiripan       jsonb            -- kemiripan embedding per pekerjaan (PRD 6.2)
);

-- Gerbang, skor, kategori, tanda, dan alasan (dihitung oleh kode).
CREATE TABLE IF NOT EXISTS skor (
    kandidat_id     bigint PRIMARY KEY REFERENCES kandidat(id) ON DELETE CASCADE,
    total           numeric(5, 1) NOT NULL,
    kategori        text NOT NULL CHECK (kategori IN ('Shortlist', 'Perlu ditinjau', 'Tidak lolos')),
    komponen        jsonb NOT NULL,
    gerbang         jsonb NOT NULL,
    bulan           jsonb NOT NULL,
    tanda           jsonb NOT NULL,
    alasan          jsonb NOT NULL,
    tanggal_proses  date NOT NULL,
    dihitung_pada   timestamptz NOT NULL DEFAULT now()
);

-- Keputusan HR (PRD 7): setiap keputusan dicatat beserta alasannya.
CREATE TABLE IF NOT EXISTS keputusan_hr (
    id              bigserial PRIMARY KEY,
    kandidat_id     bigint NOT NULL REFERENCES kandidat(id) ON DELETE CASCADE,
    keputusan       text NOT NULL CHECK (keputusan IN ('setuju', 'tolak', 'ubah_kategori')),
    kategori_baru   text CHECK (kategori_baru IN ('Shortlist', 'Perlu ditinjau', 'Tidak lolos')),
    alasan          text NOT NULL CHECK (length(trim(alasan)) > 0),
    oleh            text NOT NULL,
    dibuat_pada     timestamptz NOT NULL DEFAULT now(),
    CHECK (keputusan <> 'ubah_kategori' OR kategori_baru IS NOT NULL)
);

-- Jejak setiap langkah pipeline.
CREATE TABLE IF NOT EXISTS jejak_langkah (
    id                bigserial PRIMARY KEY,
    kandidat_id       bigint NOT NULL REFERENCES kandidat(id) ON DELETE CASCADE,
    langkah           text NOT NULL,
    status            text NOT NULL CHECK (status IN ('ok', 'gagal', 'cache', 'dilewati')),
    model             text,
    prompt_tokens     int,
    completion_tokens int,
    detik             numeric(8, 2) NOT NULL,
    jeda_429_detik    numeric(8, 2) NOT NULL DEFAULT 0,
    catatan           text,
    dibuat_pada       timestamptz NOT NULL DEFAULT now()
);

-- Versi aturan penilaian yang dipakai menghitung skor (screening.scoring.SCORING_VERSION).
-- Baris yang sudah ada sebelum kolom ini dibuat dihitung dengan v1.
ALTER TABLE skor ADD COLUMN IF NOT EXISTS versi_penilaian text NOT NULL DEFAULT 'v1';
-- Sumber bukti per tool (v2): {"AutoCAD": "pengalaman" | "skill" | "tidak"}. Kosong untuk v1.
ALTER TABLE skor ADD COLUMN IF NOT EXISTS bukti_tools jsonb NOT NULL DEFAULT '{}';

-- Bahasa CV (kode ISO 639-1) yang dideteksi kode dari teks tersamar; hanya untuk audit.
-- Kandidat lama diisi ulang saat app start (screening.language.backfill_languages).
ALTER TABLE kandidat ADD COLUMN IF NOT EXISTS bahasa_cv text;

CREATE INDEX IF NOT EXISTS jejak_langkah_kandidat ON jejak_langkah (kandidat_id);
CREATE INDEX IF NOT EXISTS skor_kategori ON skor (kategori, total DESC);

-- Jejak penghapusan data kandidat (manual oleh HR atau retensi otomatis).
-- TANPA data pribadi: tidak ada nama, nama file, kontak, atau isi CV.
-- kandidat_id sengaja tanpa FK karena kandidatnya sudah dihapus.
CREATE TABLE IF NOT EXISTS audit_hapus (
    id            bigserial PRIMARY KEY,
    kandidat_id   bigint NOT NULL,
    lowongan_id   text NOT NULL,
    dihapus_pada  timestamptz NOT NULL DEFAULT now(),
    oleh          text NOT NULL CHECK (btrim(oleh) <> ''),
    alasan        text NOT NULL CHECK (btrim(alasan) <> ''),
    jenis         text NOT NULL CHECK (jenis IN ('manual', 'retensi'))
);

-- Antrean pemrosesan (sejak batch E): /ingest hanya memeriksa dan menyimpan, worker yang
-- memproses. Status kandidat: antre -> sedang diproses -> selesai | gagal. Database lama
-- yang memakai status 'diproses' (pemrosesan sinkron) diubah ke 'sedang diproses'.
ALTER TABLE kandidat DROP CONSTRAINT IF EXISTS kandidat_status_check;
UPDATE kandidat SET status = 'sedang diproses' WHERE status = 'diproses';
ALTER TABLE kandidat ADD CONSTRAINT kandidat_status_check
    CHECK (status IN ('antre', 'sedang diproses', 'selesai', 'gagal'));
ALTER TABLE kandidat ALTER COLUMN status SET DEFAULT 'antre';

-- Berkas CV yang menunggu atau sedang diproses. Di skema `pribadi` karena memuat CV asli
-- dan nama file. Baris dihapus dalam transaksi yang sama dengan penyimpanan hasil (selesai
-- atau gagal permanen). Salinan untuk HR disimpan di pribadi.berkas_cv (di bawah).
-- Worker mengambil baris dengan SELECT ... FOR UPDATE SKIP LOCKED: dua worker tidak
-- pernah mendapat CV yang sama, dan antrean tetap ada setelah restart.
CREATE TABLE IF NOT EXISTS pribadi.antrean (
    kandidat_id    bigint PRIMARY KEY REFERENCES kandidat(id) ON DELETE CASCADE,
    berkas         bytea NOT NULL,
    nama_file      text NOT NULL,
    percobaan      int NOT NULL DEFAULT 0,          -- berapa kali sudah diambil worker
    tersedia_pada  timestamptz NOT NULL DEFAULT now(),  -- jeda setelah 429 (Retry-After)
    diambil_pada   timestamptz,                     -- NULL = menunggu di antrean
    worker         text,
    dibuat_pada    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS antrean_siap ON pribadi.antrean (tersedia_pada, kandidat_id)
    WHERE diambil_pada IS NULL;

-- CV asli dari semua jalur (form dan folder), untuk tombol "Lihat CV asli" di dashboard
-- (hanya di balik login, tidak dalam mode demo). Di skema `pribadi`; ikut terhapus oleh
-- hapus data dan retensi lewat ON DELETE CASCADE dari kandidat.
CREATE TABLE IF NOT EXISTS pribadi.berkas_cv (
    kandidat_id    bigint PRIMARY KEY REFERENCES kandidat(id) ON DELETE CASCADE,
    berkas         bytea NOT NULL,
    nama_file      text NOT NULL,
    disimpan_pada  timestamptz NOT NULL DEFAULT now()
);
