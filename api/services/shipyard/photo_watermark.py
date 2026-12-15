"""Burn a provenance watermark into shipyard photos before they are stored.

D-35: the photo itself is the evidence. The Watermark is baked into the pixels
(not drawn by the viewer), so downloading the original cannot bypass it. The
label is ``YYYY-MM-DD HH:MM:SS · 仓库名 · 操作人``:

* the timestamp comes from the database clock (``now()``) in the same
  transaction that stores the row, so it matches ``created_at`` and the audit
  trail instead of drifting with the worker's local clock;
* the warehouse name is the one the photo belongs to;
* the operator is the account that uploaded the photo.

The watermark is drawn last, at the bottom-right corner, over a translucent
band so it stays readable on both dark and light photos. The pixel count is not
changed; only pixels are painted. Two exceptions, both intentional:

* the photo is rotated upright with the EXIF orientation tag first
  (``ImageOps.exif_transpose``), so the label is not burned in sideways and the
  tag is not written back -- a phone photo that carries ``orientation=6`` will
  come out with width and height swapped;
* JPEG re-encoding drops EXIF entirely (there is no metadata to leak, and the
  client cannot re-interpret the stored pixels).

Failure policy -- *never block an upload*: since B62 the upload endpoints call
``utils.uploads.ensure_decodable`` before the bytes reach here, so decodable
input is a precondition rather than a hope. The only expected fallback is the
size check: if painting the label pushes the payload past the upload limit, the
original bytes are stored unchanged. A decode or re-encode failure is a
programming error (validation was bypassed); it is logged at ERROR and still
stores the original bytes instead of failing the request.
"""

from __future__ import annotations

import logging
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont, ImageOps
from sqlalchemy import text

from utils.uploads import MAX_UPLOAD_BYTES

_LOGGER = logging.getLogger(__name__)

# Pillow format + encoder per accepted content type; the content type is
# already validated against this set by the services before the watermark runs.
_SAVE_FORMAT = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
}

# Font size scales with the photo so the label is legible at any resolution,
# but never becomes a 3-pixel smudge or a paragraph.
_FONT_RATIO = 0.032
_FONT_MIN = 12
_FONT_MAX = 48
_BAND_ALPHA = 140
_TEXT_ALPHA = 235
_MARGIN_RATIO = 0.012


def watermark_label(db, *, warehouse_id: int, actor: str) -> str:
    """Build the watermark label from the database clock and warehouse name."""
    row = db.execute(
        text(
            """
            SELECT to_char(now(), 'YYYY-MM-DD HH24:MI:SS') AS stamp,
                   w.warehouse_name
              FROM warehouses w
             WHERE w.warehouse_id = :warehouse_id
            """
        ),
        {"warehouse_id": warehouse_id},
    ).fetchone()
    if row is None:
        return f"{_unknown_stamp()} · #{warehouse_id} · {actor}"
    return f"{row.stamp} · {row.warehouse_name} · {actor}"


def _unknown_stamp() -> str:
    # Only reached when the warehouse row vanished mid-request; keep the label
    # shape stable instead of blowing up the upload.
    return "0000-00-00 00:00:00"


def _font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1 has no sized default font
        return ImageFont.load_default()


def _font_size(width: int, height: int) -> int:
    scaled = int(min(width, height) * _FONT_RATIO)
    return max(_FONT_MIN, min(scaled, _FONT_MAX))


def draw_watermark(image: Image.Image, label: str) -> Image.Image:
    """Return a copy of ``image`` with ``label`` painted bottom-right."""
    base = image.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = _font(_font_size(*base.size))
    left, top, right, bottom = draw.textbbox((0, 0), label, font=font)
    text_width = right - left
    text_height = bottom - top
    margin = max(2, int(min(base.size) * _MARGIN_RATIO))
    x = max(0, base.size[0] - text_width - margin * 2)
    y = max(0, base.size[1] - text_height - margin * 2)
    draw.rectangle(
        [x, y, x + text_width + margin * 2, y + text_height + margin * 2],
        fill=(0, 0, 0, _BAND_ALPHA),
    )
    draw.text(
        (x + margin - left, y + margin - top),
        label,
        font=font,
        fill=(255, 255, 255, _TEXT_ALPHA),
    )
    return Image.alpha_composite(base, overlay)


def _encode(image: Image.Image, image_format: str) -> bytes:
    buffer = BytesIO()
    if image_format == "JPEG":
        image.convert("RGB").save(buffer, "JPEG", quality=92)
    elif image_format == "WEBP":
        image.save(buffer, "WEBP", quality=92, method=4)
    else:
        image.save(buffer, "PNG")
    return buffer.getvalue()


def _decode(content: bytes) -> Image.Image | None:
    """Decode the bytes upright (EXIF orientation applied), or ``None``."""
    try:
        with Image.open(BytesIO(content)) as opened:
            opened.load()
            # Returns a detached copy either way, so the closed file handle is
            # never touched again.
            return ImageOps.exif_transpose(opened)
    except Exception:  # noqa: BLE001 - the caller decides what a failure means
        return None


def apply_watermark(content: bytes, content_type: str, label: str) -> bytes:
    """Return ``content`` with the watermark burned in, or ``content`` as-is.

    Undecodable bytes, encoder failures and an over-limit result all fall back
    to the original bytes; the caller stores whatever comes back. Only the
    over-limit case is expected in production -- the upload endpoints reject
    undecodable bytes before this point.
    """
    image_format = _SAVE_FORMAT.get(content_type)
    if image_format is None or not content:
        return content
    image = _decode(content)
    if image is None:
        _LOGGER.error(
            "shipyard photo watermark skipped: undecodable image reached the "
            "watermark, upload validation was bypassed "
            "(content_type=%s, bytes=%d)",
            content_type,
            len(content),
        )
        return content
    try:
        payload = _encode(draw_watermark(image, label), image_format)
    except Exception:  # noqa: BLE001 - never fail an upload over the watermark
        _LOGGER.warning(
            "shipyard photo watermark skipped: re-encode failed "
            "(content_type=%s, bytes=%d)",
            content_type,
            len(content),
            exc_info=True,
        )
        return content
    if len(payload) > MAX_UPLOAD_BYTES:
        _LOGGER.warning(
            "shipyard photo watermark skipped: watermarked size %d exceeds the "
            "%d byte limit (content_type=%s)",
            len(payload),
            MAX_UPLOAD_BYTES,
            content_type,
        )
        return content
    return payload


def watermark_photo(
    db,
    *,
    content: bytes,
    content_type: str,
    warehouse_id: int,
    actor: str,
) -> bytes:
    """Convenience wrapper used by both photo write paths.

    The database clock / warehouse-name lookup only runs for bytes that actually
    decode. Undecodable bytes cannot reach a write path any more (the endpoint
    returns 415 first), so that branch is a defensive last resort.
    """
    if content_type not in _SAVE_FORMAT or not content:
        return content
    if _decode(content) is None:
        return apply_watermark(content, content_type, "")
    label = watermark_label(db, warehouse_id=warehouse_id, actor=actor)
    return apply_watermark(content, content_type, label)
