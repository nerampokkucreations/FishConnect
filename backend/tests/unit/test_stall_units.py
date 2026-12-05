"""Unit tests for stall rules that need no database."""

import io
from datetime import UTC, datetime, time
from types import SimpleNamespace

import pytest
from PIL import Image

from app.modules.images.processing import UploadInvalid, normalize_image
from app.modules.images.storage import LocalStorage
from app.modules.stalls.errors import FeeBandsInvalid
from app.modules.stalls.serializers import is_open_now
from app.modules.stalls.services import _check_region, _validate_bands
from tests.stall_helpers import image_bytes


def test_jpeg_is_reencoded_as_webp_without_exif():
    original = image_bytes("JPEG", exif=True)
    assert b"SecretPhoneMaker" in original
    webp, width, height = normalize_image(original, max_side=1600)
    assert b"SecretPhoneMaker" not in webp
    with Image.open(io.BytesIO(webp)) as image:
        assert image.format == "WEBP"
        assert not image.getexif()
        assert (image.width, image.height) == (width, height) == (800, 600)


def test_large_images_are_resized_and_png_alpha_is_kept():
    webp, width, height = normalize_image(image_bytes("PNG", size=(3200, 1600)), max_side=1600)
    assert (width, height) == (1600, 800)
    with Image.open(io.BytesIO(webp)) as image:
        assert image.mode == "RGBA"


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"<?php echo 'hi'; ?>",
        b"GIF89a" + b"\x00" * 100,
        image_bytes("JPEG")[:200],  # truncated
        image_bytes("BMP", exif=False),  # decodable but not an allowed type
    ],
)
def test_invalid_uploads_are_rejected(data):
    with pytest.raises(UploadInvalid):
        normalize_image(data, max_side=1600)


def test_decompression_bomb_is_rejected():
    out = io.BytesIO()
    Image.new("1", (9000, 9000)).save(out, format="PNG")  # tiny file, 81 M pixels
    with pytest.raises(UploadInvalid):
        normalize_image(out.getvalue(), max_side=1600)


def test_storage_keys_cannot_escape_the_upload_root(tmp_path):
    storage = LocalStorage(tmp_path)
    storage.save("tenants/a/stalls/x.webp", b"data")
    assert storage.exists("tenants/a/stalls/x.webp")
    for key in ("../outside.txt", "tenants/../../etc/passwd"):
        with pytest.raises(ValueError):
            storage.path(key)
    storage.delete("tenants/a/stalls/x.webp")
    assert not storage.exists("tenants/a/stalls/x.webp")


def _band(a, b, fee="20.00"):
    return {"from_m": a, "to_m": b, "fee": fee}


def test_fee_bands_must_be_contiguous_from_zero_and_cover_the_radius():
    _validate_bands([_band(2000, 3000), _band(0, 2000)], 3000)  # order doesn't matter
    cases = {
        "GAP": [_band(0, 3000), _band(4000, 6000)],  # AC-M02-4
        "OVERLAP": [_band(0, 3000), _band(2500, 6000)],
        "DOES_NOT_COVER_RADIUS": [_band(0, 2000)],
    }
    for problem, bands in cases.items():
        with pytest.raises(FeeBandsInvalid) as info:
            _validate_bands(bands, 3000)
        assert info.value.details["problem"] == problem
    with pytest.raises(FeeBandsInvalid):
        _validate_bands([_band(500, 3000)], 3000)  # must start at 0
    with pytest.raises(FeeBandsInvalid):
        _validate_bands([], 3000)


@pytest.mark.parametrize(
    ("pincode", "lat", "lng", "ok"),
    [
        ("682011", 9.98, 76.30, True),
        ("560001", 9.98, 76.30, False),  # Bengaluru PIN (AC-M01-5)
        ("682011", 12.97, 77.59, False),  # Bengaluru coordinates
        ("695001", 8.50, 76.95, True),  # Thiruvananthapuram
    ],
)
def test_kerala_region_check(pincode, lat, lng, ok):
    if ok:
        _check_region(pincode, lat, lng)
    else:
        with pytest.raises(Exception) as info:
            _check_region(pincode, lat, lng)
        assert info.value.code == "LOCATION_OUT_OF_REGION"


def test_open_now_uses_india_time():
    # Monday 06:00-12:00 IST. 05:30 UTC = 11:00 IST (open); 07:00 UTC = 12:30 IST (closed)
    rows = [SimpleNamespace(day_of_week=1, opens_at=time(6), closes_at=time(12))]
    assert is_open_now(rows, datetime(2026, 12, 7, 5, 30, tzinfo=UTC))
    assert not is_open_now(rows, datetime(2026, 12, 7, 7, 0, tzinfo=UTC))
    assert not is_open_now(rows, datetime(2026, 12, 8, 5, 30, tzinfo=UTC))  # Tuesday


def test_storage_delete_failure_does_not_raise(tmp_path, monkeypatch, app):
    storage = LocalStorage(tmp_path)
    storage.save("a.webp", b"x")

    def locked(*_args, **_kwargs):
        raise PermissionError("file in use")

    monkeypatch.setattr("pathlib.Path.unlink", locked)
    with app.app_context():
        storage.delete("a.webp")  # logged, not raised
