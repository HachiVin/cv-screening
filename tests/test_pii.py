"""Test penyamaran data pribadi memakai teks buatan (CV asli tidak di-commit)."""

import pytest

from screening.pii import detect_names, find_leaks, mask_pii

CV = """Rina Kartika Sari
Jl. Mawar No. 5 RT 01/RW 02, Kel. Sukajadi, Bandung, Jawa Barat 40162
+62 812-3456-7890 | rina.kartika@gmail.com | linkedin.com/in/rina-kartika-sari
PROFIL
Saya RINA KARTIKA SARI, lulusan arsitektur. I was born in Semarang, 17 November 2000.
Tempat, Tanggal Lahir: Bandung, 5 Mei 1999
PENGALAMAN
PT Bangun Rekaan Sejahtera, Depok
Site Architect (Mar 2022 - Saat ini)
Jan 2018 - Dec 2021 Drafter di CV Karya Rekaan Mandiri, Bekasi
Proyek rumah 2 lantai 290m2 (2019), lahan 1.200 m2
PENDIDIKAN
SMKN 3 Kuningan (2018-2021), IPK 3.27/4.00, TOEFL 606
Referensi: Rina dapat dihubungi melalui sari@studio.id
"""


@pytest.fixture(scope="module")
def result():
    return mask_pii(CV)


def test_name_from_header_and_all_case_variants(result) -> None:
    assert result.found.names == ["Rina Kartika Sari"]
    assert "Saya [NAMA], lulusan" in result.masked_text
    assert "Referensi: [NAMA] dapat" in result.masked_text
    assert "rina" not in result.masked_text.lower()


def test_email_with_name_masked(result) -> None:
    assert "rina.kartika@gmail.com" in result.found.emails
    assert "[EMAIL]" in result.masked_text
    assert "@" not in result.masked_text


@pytest.mark.parametrize(
    "phone",
    [
        "+62 812-3456-7890",
        "+6281234567890",
        "6281234567890",
        "081234567890",
        "0812 3456 7890",
        "(0812) 3456-7890",
        "+62 (812) 3456 7890",
        "+ 6281234567890",
    ],
)
def test_phone_formats(phone: str) -> None:
    masked = mask_pii(f"Budi\nHP: {phone} | kerja 2019-2021\n").masked_text
    assert masked.split("\n")[1] == "HP: [TELEPON] | kerja 2019-2021"


def test_birth_date_masked_with_label_kept(result) -> None:
    assert "I was born in [TANGGAL_LAHIR]." in result.masked_text
    assert "Tempat, Tanggal Lahir: [TANGGAL_LAHIR]" in result.masked_text
    assert sorted(result.found.birth_dates) == ["Bandung, 5 Mei 1999", "Semarang, 17 November 2000"]


def test_date_of_birth_numeric() -> None:
    masked = mask_pii("Budi\nDate of Birth: 12/03/2000\nKerja 12/2020 - 03/2022\n").masked_text
    assert "Date of Birth: [TANGGAL_LAHIR]" in masked
    assert "Kerja 12/2020 - 03/2022" in masked


def test_address_street_and_postal_masked_city_kept(result) -> None:
    line = result.masked_text.split("\n")[1]
    assert line == "[ALAMAT], Bandung, Jawa Barat [ALAMAT]"
    assert "40162" in result.found.addresses


def test_address_label_anywhere() -> None:
    masked = mask_pii("Budi\nRINGKASAN\nAlamat: Gg. Kenanga 12B, Kota Bekasi\n").masked_text
    assert "Alamat: [ALAMAT], Kota Bekasi" in masked


def test_profile_link_masked(result) -> None:
    assert "linkedin.com/in/rina-kartika-sari" in result.found.links
    assert "[TELEPON] | [EMAIL] | [LINK]" in result.masked_text


def test_work_and_education_details_untouched(result) -> None:
    for keep in [
        "PT Bangun Rekaan Sejahtera, Depok",
        "(Mar 2022 - Saat ini)",
        "Jan 2018 - Dec 2021 Drafter di CV Karya Rekaan Mandiri, Bekasi",
        "Proyek rumah 2 lantai 290m2 (2019), lahan 1.200 m2",
        "SMKN 3 Kuningan (2018-2021), IPK 3.27/4.00, TOEFL 606",
    ]:
        assert keep in result.masked_text


def test_no_leaks_after_masking(result) -> None:
    assert find_leaks(result.masked_text, result.found) == []


def test_leak_check_detects_unmasked_text(result) -> None:
    leaks = find_leaks(CV, result.found)
    assert any(leak.startswith("nama") for leak in leaks)
    assert any(leak.startswith("telepon") for leak in leaks)


def test_name_skips_title_and_spaced_heading() -> None:
    text = "CURRICULUM VITAE\nA R C H I T E C T\nRudi\nP R O F I L E\n"
    assert detect_names(text) == ["Rudi"]


def test_single_word_name_with_broken_spacing() -> None:
    masked = mask_pii("Rudi\nProyek oleh R udi dan RUDI, bukan Rudiyanto.\n").masked_text
    assert masked.split("\n")[1] == "Proyek oleh [NAMA] dan [NAMA], bukan Rudiyanto."


# ---------------------------------------------------------------- validasi baris nama (D1)


def test_no_name_on_top_means_no_guess_but_contacts_still_masked() -> None:
    text = (
        "PROFILE\nrina.k@gmail.com | 0812-3456-7890 | linkedin.com/in/rina-k\n"
        "Arsitek yang berpengalaman dalam desain rumah tinggal.\nPENGALAMAN KERJA\n"
    )
    result = mask_pii(text)
    assert result.found.names == []  # tidak menebak nama
    assert "[NAMA]" not in result.masked_text
    assert result.masked_text.split("\n")[1] == "[EMAIL] | [TELEPON] | [LINK]"


def test_truncated_short_line_is_not_a_name() -> None:
    # baris pendek hasil potongan paragraf, sebelum ada nama apa pun
    text = "[NAMA]\n[TELEPON] | [EMAIL] |\neagerness to learn\nkemampuan interpersonal yang baik\n"
    assert detect_names(text) == []
    assert detect_names("Architectural Solutions 2024\nSkills\n") == []  # angka, judul


def test_single_word_and_all_caps_names() -> None:
    assert detect_names("Yoga\nArsitek\n") == ["Yoga"]
    assert detect_names("SITI NUR AZIZAH\nJunior Architect\n") == ["SITI NUR AZIZAH"]
    assert detect_names("Muhammad bin Ali\n") == ["Muhammad bin Ali"]  # partikel kecil
    assert detect_names("Siti Nur Azizah Putri Lestari\n") == []  # lebih dari 4 kata


def test_indonesian_text_full_of_yang_keeps_common_words() -> None:
    text = (
        "Seorang profesional yang berdedikasi\n"  # bukan nama: memuat kata umum
        "Saya bekerja dengan tim yang beragam dan proyek yang besar di Jakarta.\n"
    )
    result = mask_pii(text)
    assert result.found.names == [] and result.masked_text == text
    # baris yang memuat kata umum ditolak seluruhnya, jadi "yang" tidak pernah disamarkan
    masked = mask_pii("Rina Yang\nRina mengerjakan proyek yang besar.\n")
    assert masked.found.names == [] and "yang besar" in masked.masked_text
