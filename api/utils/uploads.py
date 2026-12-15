"""Bounded upload helpers shared by shipyard file and photo endpoints."""

from __future__ import annotations

from io import BytesIO

from PIL import Image
from werkzeug.datastructures import FileStorage

MAX_UPLOAD_BYTES = 10 * 1024 * 1024

# A 10 MiB file can still decode into a gigapixel canvas (a compressed solid
# colour); cap the decoded size so one upload cannot exhaust the worker.
MAX_IMAGE_PIXELS = 64_000_000

_UNPARSEABLE_MESSAGE = "照片无法解析，请重新拍摄或换一张"

_IMAGE_FORMAT_BY_CONTENT_TYPE = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
}


class UploadTooLargeError(ValueError):
    """The uploaded payload exceeds the endpoint's byte limit."""


class UnsupportedImageError(ValueError):
    """The uploaded bytes are not a supported raster image."""


def safe_upload_name(raw_name: str, *, fallback: str) -> str:
    name = (raw_name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    name = "".join(char for char in name if char.isprintable()).strip()
    return (name or fallback)[:255]


def read_upload_bytes(
    uploaded: FileStorage,
    *,
    max_bytes: int = MAX_UPLOAD_BYTES,
) -> bytes:
    content = uploaded.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise UploadTooLargeError("上传文件超过大小限制")
    return content


def detect_image_content_type(content: bytes) -> str:
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(content) >= 12 and content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    raise UnsupportedImageError("仅支持 JPEG、PNG 或 WebP 照片")


def ensure_decodable(content: bytes, content_type: str) -> None:
    """Reject bytes that only *look* like an image.

    ``detect_image_content_type`` sniffs four magic bytes, so a truncated file or
    a renamed document passes that sniff and then fails everywhere downstream
    (watermarking, OCR, and the operator's own eyes). Decoding here keeps a
    non-image out of the evidence table in the first place.

    Raises the same ``UnsupportedImageError`` as the magic-byte sniff, i.e. the
    client still sees 415 ``unsupported_file_type`` and needs no new error code.
    """
    expected_format = _IMAGE_FORMAT_BY_CONTENT_TYPE.get(content_type)
    if expected_format is None:
        raise UnsupportedImageError("仅支持 JPEG、PNG 或 WebP 照片")
    try:
        with Image.open(BytesIO(content)) as probe:
            if probe.format != expected_format:
                raise UnsupportedImageError(_UNPARSEABLE_MESSAGE)
            width, height = probe.size
            probe.verify()
        if width * height > MAX_IMAGE_PIXELS:
            raise UnsupportedImageError(
                f"照片分辨率过大（{width}×{height}），请压缩后重试"
            )
        with Image.open(BytesIO(content)) as image:
            image.load()
    except UnsupportedImageError:
        raise
    except Exception:
        raise UnsupportedImageError(_UNPARSEABLE_MESSAGE) from None
