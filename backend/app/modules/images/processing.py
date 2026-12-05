"""Image validation and normalisation.

Uploads are decoded with Pillow (the declared content type and file name are ignored),
limited in size and pixel count, auto-rotated, resized and **re-encoded as WebP**. Re-encoding
drops EXIF (GPS location, device data) and anything else embedded in the original file.
"""

from __future__ import annotations

import io
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.errors import APIError

ALLOWED_FORMATS = frozenset({"JPEG", "PNG", "WEBP"})
MAX_PIXELS = 40_000_000  # ~ 7700 x 5200; larger inputs are rejected (decompression bombs)
OUTPUT_CONTENT_TYPE = "image/webp"


class UploadInvalid(APIError):
    status_code = 400
    code = "UPLOAD_INVALID"
    message = "Upload a JPEG, PNG or WebP image."


def normalize_image(data: bytes, *, max_side: int) -> tuple[bytes, int, int]:
    """Return (webp_bytes, width, height) or raise UploadInvalid."""
    if not data:
        raise UploadInvalid("The file is empty.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as probe:
                if probe.format not in ALLOWED_FORMATS:
                    raise UploadInvalid()
                if probe.width * probe.height > MAX_PIXELS:
                    raise UploadInvalid("The image dimensions are too large.")
                probe.verify()
            with Image.open(io.BytesIO(data)) as source:
                source.load()
                image = ImageOps.exif_transpose(source)
                has_alpha = image.mode in ("RGBA", "LA") or "transparency" in image.info
                image = image.convert("RGBA" if has_alpha else "RGB")
                image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
                out = io.BytesIO()
                image.save(out, format="WEBP", quality=82, method=4)  # no exif= -> stripped
                return out.getvalue(), image.width, image.height
    except UploadInvalid:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        SyntaxError,
        ValueError,
    ) as exc:
        raise UploadInvalid("The file is not a valid image.") from exc
