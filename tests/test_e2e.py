"""Test pembantu e2e (tanpa jaringan)."""

from screening.e2e import summarize


def test_summarize_success_and_error() -> None:
    body = {"kandidat_id": 5, "kategori": "Tidak lolos", "skor": 43.6, "tanda": ["a", "b"]}
    assert summarize(200, body) == "kandidat 5: Tidak lolos 43.6, 2 tanda"
    assert "sudah pernah" in summarize(409, {"detail": {"pesan": "CV ini sudah pernah dikirim"}})
