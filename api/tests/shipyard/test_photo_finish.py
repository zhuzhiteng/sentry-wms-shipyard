"""B62: photos must decode on upload, and upright before the watermark.

Two facts this file pins down:

* ``utils.uploads.ensure_decodable`` rejects the historical 16-byte PNG header
  stub, so a non-image never reaches the evidence table;
* the watermark rotates EXIF-oriented photos upright before painting, which
  swaps width and height for an ``orientation=6`` JPEG and does not write the
  tag back.

The shared ``PNG_BYTES`` fixture is a real 1x1 PNG since B62, so every upload in
the shipyard suite exercises the same code path as a phone photo.
"""

from __future__ import annotations

import hashlib
from io import BytesIO

import pytest
from PIL import Image, ImageChops

from shipyard.helpers import BROKEN_PNG_BYTES, PNG_BYTES
from tests.shipyard.test_outbound_exception import _ocr_result, _prepare_task
from tests.shipyard.test_photo_governance import (
    DOWNLOAD_URL,
    EXCEPTION_PHOTO_URL,
    LABEL_URL,
    TASK_LABEL_URL,
    _one,
    _open,
    _photo_row,
    _png,
    _post_photo,
    _ticket,
)
from tests.shipyard.test_shipyard_acceptance_sheets import (
    _upload_acceptance_sheet,
)

from services.shipyard import photo_watermark, receipt_service
from utils import uploads

ORIENTATION_TAG = 274


def _stub_receipt_ocr(monkeypatch, ticket, suffix="1-1"):
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: _ocr_result(
            {
                "ship_no": ticket["ship_no"],
                "engineering_no": ticket["ship_no"],
                "production_drawing_no": "D-001",
                "material_code": "MAT-PHOTO",
                "item_name": "船用支架",
                "item_spec": "S-PHOTO",
                "batch_no": f"{ticket['ship_no']}-BATCH-1",
                "tag_suffix": suffix,
                "label_quantity": "4",
            }
        ),
    )


def _rotated_jpeg(width=4, height=2):
    """A JPEG that claims it needs a 90 degree clockwise rotation to be upright."""
    buffer = BytesIO()
    source = Image.new("RGB", (width, height), (200, 30, 30))
    exif = source.getexif()
    exif[ORIENTATION_TAG] = 6
    source.save(buffer, "JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def _orientation(content):
    with Image.open(BytesIO(content)) as image:
        return image.getexif().get(ORIENTATION_TAG)


def _upload_label(client, headers, ticket, content, name="photo.png"):
    return _post_photo(
        client,
        headers,
        LABEL_URL.format(ticket_id=ticket["ticket_id"]),
        content,
        name=name,
    )


def _photo_count_for_ticket(ticket_id):
    return _one(
        "SELECT count(*) FROM shipyard_photos WHERE ticket_id = %s",
        (ticket_id,),
    )[0]


# --- fixtures and the validation helper -----------------------------------


def test_the_shared_upload_fixture_is_a_real_image():
    with _open(PNG_BYTES) as image:
        image.load()
        assert image.format == "PNG"
        assert image.size == (1, 1)
    with pytest.raises(OSError):
        with Image.open(BytesIO(BROKEN_PNG_BYTES)) as broken:
            broken.load()


def test_ensure_decodable_accepts_a_real_png_and_rejects_the_stub():
    uploads.ensure_decodable(PNG_BYTES, "image/png")
    with pytest.raises(uploads.UnsupportedImageError) as excinfo:
        uploads.ensure_decodable(BROKEN_PNG_BYTES, "image/png")
    assert "无法解析" in str(excinfo.value)


def test_ensure_decodable_rejects_a_mislabelled_content_type():
    with pytest.raises(uploads.UnsupportedImageError) as excinfo:
        uploads.ensure_decodable(PNG_BYTES, "image/jpeg")
    assert "无法解析" in str(excinfo.value)


# --- happy path -----------------------------------------------------------


def test_a_label_photo_is_stored_decodable_and_watermarked(
    client, auth_headers, monkeypatch
):
    ticket = _ticket(client, auth_headers)
    _stub_receipt_ocr(monkeypatch, ticket)
    response = _upload_label(client, auth_headers, ticket, PNG_BYTES)
    assert response.status_code == 201, response.get_json()

    row = _photo_row(response.get_json()["photo"]["photo_id"])
    stored = bytes(row[5])
    assert stored != PNG_BYTES  # the label was burned in
    assert row[3] == len(stored)
    assert row[4] == hashlib.sha256(stored).hexdigest()
    with _open(stored) as after:
        assert after.size == (1, 1)  # pixel count unchanged


def test_the_watermark_lands_in_the_bottom_right_corner(
    client, auth_headers, monkeypatch
):
    ticket = _ticket(client, auth_headers)
    _stub_receipt_ocr(monkeypatch, ticket)
    original = _png(320, 240)
    response = _upload_label(client, auth_headers, ticket, original)
    assert response.status_code == 201, response.get_json()

    stored = bytes(_photo_row(response.get_json()["photo"]["photo_id"])[5])
    with _open(original) as before, _open(stored) as after:
        assert after.size == before.size
        diff = ImageChops.difference(
            before.convert("RGB"), after.convert("RGB")
        )
        box = diff.getbbox()
        assert box is not None
        # The label is anchored bottom-right: it reaches past the horizontal
        # middle of the photo and starts below the vertical middle.
        assert box[2] > before.size[0] // 2
        assert box[1] > before.size[1] // 2


def test_a_watermarked_photo_can_still_be_downloaded(
    client, auth_headers, monkeypatch
):
    ticket = _ticket(client, auth_headers)
    _stub_receipt_ocr(monkeypatch, ticket)
    response = _upload_label(client, auth_headers, ticket, PNG_BYTES)
    assert response.status_code == 201, response.get_json()
    photo = response.get_json()["photo"]

    download = client.get(
        DOWNLOAD_URL.format(photo_id=photo["photo_id"]), headers=auth_headers
    )
    assert download.status_code == 200
    assert download.data == bytes(_photo_row(photo["photo_id"])[5])
    assert hashlib.sha256(download.data).hexdigest() == photo["file_sha256"]
    with _open(download.data) as image:
        image.load()
        assert image.size == (1, 1)


# --- rejection: the image must decode ------------------------------------


def test_a_broken_image_is_rejected_and_stores_no_photo(
    client, auth_headers, monkeypatch
):
    ticket = _ticket(client, auth_headers)
    _stub_receipt_ocr(monkeypatch, ticket)
    before = _photo_count_for_ticket(ticket["ticket_id"])

    response = _upload_label(client, auth_headers, ticket, BROKEN_PNG_BYTES)
    assert response.status_code == 415
    body = response.get_json()
    assert body["error"] == "unsupported_file_type"
    assert "无法解析" in body["message"]
    assert _photo_count_for_ticket(ticket["ticket_id"]) == before


def test_a_broken_image_is_rejected_by_the_acceptance_sheet_upload(
    client, auth_headers,
):
    before = _one("SELECT count(*) FROM shipyard_acceptance_sheets")[0]
    response = _upload_acceptance_sheet(
        client, auth_headers, content=BROKEN_PNG_BYTES
    )
    assert response.status_code == 415
    assert response.get_json()["error"] == "unsupported_file_type"
    after = _one("SELECT count(*) FROM shipyard_acceptance_sheets")[0]
    assert after == before


def test_a_broken_image_is_rejected_by_both_outbound_uploads(
    client, auth_headers, monkeypatch
):
    flow = _prepare_task(client, auth_headers, monkeypatch)
    task_id = flow["task"]["task_id"]
    before = _one(
        "SELECT count(*) FROM shipyard_photos WHERE outbound_task_id = %s",
        (task_id,),
    )[0]

    label = _post_photo(
        client,
        auth_headers,
        TASK_LABEL_URL.format(task_id=task_id),
        BROKEN_PNG_BYTES,
        name="outbound-label.png",
    )
    assert label.status_code == 415
    assert label.get_json()["error"] == "unsupported_file_type"

    exception = client.post(
        EXCEPTION_PHOTO_URL.format(task_id=task_id),
        data={
            "photo_kind": "PALLET",
            "file": (BytesIO(BROKEN_PNG_BYTES), "pallet.png"),
        },
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert exception.status_code == 415
    assert exception.get_json()["error"] == "unsupported_file_type"

    after = _one(
        "SELECT count(*) FROM shipyard_photos WHERE outbound_task_id = %s",
        (task_id,),
    )[0]
    assert after == before


def test_an_oversized_pixel_count_is_rejected(
    client, auth_headers, monkeypatch
):
    # The byte limit cannot stop a compressed solid colour from expanding into a
    # gigapixel canvas; the decoded-size guard is the second line of defence.
    ticket = _ticket(client, auth_headers)
    _stub_receipt_ocr(monkeypatch, ticket)
    monkeypatch.setattr(uploads, "MAX_IMAGE_PIXELS", 0)

    response = _upload_label(client, auth_headers, ticket, PNG_BYTES)
    assert response.status_code == 415
    assert "分辨率" in response.get_json()["message"]


# --- EXIF orientation -----------------------------------------------------


def test_an_exif_rotated_photo_is_stored_upright(
    client, auth_headers, monkeypatch
):
    ticket = _ticket(client, auth_headers)
    _stub_receipt_ocr(monkeypatch, ticket)
    original = _rotated_jpeg(4, 2)
    assert _orientation(original) == 6
    with _open(original) as before:
        assert before.size == (4, 2)

    response = _upload_label(
        client, auth_headers, ticket, original, name="rotated.jpg"
    )
    assert response.status_code == 201, response.get_json()

    stored = bytes(_photo_row(response.get_json()["photo"]["photo_id"])[5])
    with _open(stored) as after:
        assert after.size == (2, 4)  # rotated upright: width/height swapped
        assert after.getexif().get(ORIENTATION_TAG) is None
    assert stored != original


# --- the one fallback that is still expected ------------------------------


def test_a_watermarked_payload_over_the_limit_keeps_the_original(
    monkeypatch, caplog
):
    original = _png(320, 240)
    monkeypatch.setattr(photo_watermark, "MAX_UPLOAD_BYTES", 10)

    result = photo_watermark.apply_watermark(
        original, "image/png", "2026-12-14 09:30:00 · 仓 · 人"
    )
    assert result == original
    assert "exceeds" in caplog.text
