import pytest

from app.services.photographer_service import MAX_UPLOAD_FILE_NAME_BYTES, upload_file_name


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("IMG_0001.jpg", "IMG_0001.jpg"),
        ("Hästhopp 1.jpg", "Hästhopp 1.jpg"),
        ("../../../www/index.html", "index.html"),
        ("C:\\Users\\anna\\IMG_2.jpg", "IMG_2.jpg"),
        ("a\\..\\b.jpg", "b.jpg"),
        ("bad\x00name\n.jpg", "badname.jpg"),
        ("", "photo.jpg"),
        (None, "photo.jpg"),
        ("..", "photo.jpg"),
        ("folder/", "photo.jpg"),
    ],
)
def test_upload_file_name_is_one_safe_name(raw, expected):
    assert upload_file_name(raw) == expected


def test_long_upload_file_name_is_shortened_and_keeps_its_extension():
    name = upload_file_name("ö" * 300 + ".JPG")

    assert len(name.encode()) <= MAX_UPLOAD_FILE_NAME_BYTES
    assert name.endswith(".JPG")
    assert name.startswith("ööö")
