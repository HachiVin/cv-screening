"""Test pembantu e2e (tanpa jaringan)."""

from screening.e2e import summarize


def test_summarize_done_failed_and_rejected() -> None:
    body = {"kandidat_id": 5, "status": "selesai", "kategori": "Tidak lolos", "skor": 43.6,
            "tanda": ["a", "b"]}  # fmt: skip
    assert summarize(body) == "kandidat 5: Tidak lolos 43.6, 2 tanda"
    failed = {"kandidat_id": 6, "status": "gagal", "alasan": "kuota LLM habis (429)"}
    assert summarize(failed) == "kandidat 6: gagal kuota LLM habis (429)"
    assert "sudah pernah" in summarize({"detail": {"pesan": "CV ini sudah pernah dikirim"}})
