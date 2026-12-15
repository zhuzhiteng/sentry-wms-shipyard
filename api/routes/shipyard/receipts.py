"""Photo OCR, evidence download and actual receipt endpoints."""

from __future__ import annotations

from io import BytesIO

from flask import g, jsonify, request, send_file

from middleware.auth_middleware import (
    check_warehouse_access,
    require_admin_or_page_permission,
    require_auth,
)
from middleware.db import with_db
from schemas.shipyard import (
    ReceiveTicketRequest,
    ShortageReportRequest,
)
from services.shipyard.errors import PalletValidationError, PhotoPurgedError
from services.shipyard.label_mismatch_service import (
    try_record_label_mismatch,
)
from services.shipyard.receipt_exception_service import (
    try_record_ticket_receipt_exception,
)
from services.shipyard.receipt_service import (
    confirm_ticket_receipt,
    get_photo,
    get_ticket_context,
    recognize_ticket_label_photo,
    report_ticket_shortage,
)
from utils.uploads import (
    UnsupportedImageError,
    UploadTooLargeError,
    detect_image_content_type,
    ensure_decodable,
    read_upload_bytes,
    safe_upload_name,
)
from utils.validation import validate_body

from . import require_shipyard_roles, shipyard_bp

RECEIPT_WRITE_ROLES = ("SHIPYARD_MANAGER", "RECEIVER")


def _check_ticket_access(ticket_id):
    context = get_ticket_context(g.db, str(ticket_id))
    ok, denied = check_warehouse_access(context.warehouse_id)
    return context, ok, denied


@shipyard_bp.post("/inbound/tickets/<uuid:ticket_id>/label-recognition")
@require_auth
@require_shipyard_roles(*RECEIPT_WRITE_ROLES)
@require_admin_or_page_permission("inbound")
@with_db
def recognize_inbound_ticket_label(ticket_id):
    if not request.mimetype.startswith("multipart/form-data"):
        return jsonify(
            {
                "error": "unsupported_media_type",
                "message": "请使用 multipart/form-data 上传吊牌照片",
            }
        ), 415
    _context, ok, denied = _check_ticket_access(ticket_id)
    if not ok:
        return denied
    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "file_required"}), 400
    try:
        content = read_upload_bytes(uploaded)
        content_type = detect_image_content_type(content)
        ensure_decodable(content, content_type)
    except UploadTooLargeError as exc:
        return jsonify({"error": "file_too_large", "message": str(exc)}), 413
    except UnsupportedImageError as exc:
        return jsonify({"error": "unsupported_file_type", "message": str(exc)}), 415
    payload = recognize_ticket_label_photo(
        g.db,
        ticket_id=str(ticket_id),
        file_name=safe_upload_name(uploaded.filename, fallback="pallet-label"),
        content_type=content_type,
        content=content,
        uploaded_by=g.current_user["username"],
    )
    return jsonify(payload), 201


@shipyard_bp.post("/inbound/tickets/<uuid:ticket_id>/receipts")
@require_auth
@require_shipyard_roles(*RECEIPT_WRITE_ROLES)
@require_admin_or_page_permission("inbound")
@validate_body(ReceiveTicketRequest)
@with_db
def receive_inbound_ticket(ticket_id, validated):
    _context, ok, denied = _check_ticket_access(ticket_id)
    if not ok:
        return denied
    try:
        payload = confirm_ticket_receipt(
            g.db,
            ticket_id=str(ticket_id),
            validated=validated,
            received_by=g.current_user["username"],
        )
    except PalletValidationError as exc:
        # D-23: a rejected receipt is still rejected exactly as before; the
        # mismatch record is written afterwards, in its own session (the
        # rollback releases the ticket row lock the insert needs).
        mismatch = getattr(exc, "label_mismatch", None)
        if mismatch is not None:
            g.db.rollback()
            try_record_label_mismatch(mismatch)
        raise
    # D-19: the first confirmed receipt opens/backfills the manifest exception.
    try_record_ticket_receipt_exception(
        g.db,
        ticket_id=str(ticket_id),
        actor=g.current_user["username"],
    )
    return jsonify(payload)


@shipyard_bp.put("/inbound/tickets/<uuid:ticket_id>/shortage")
@require_auth
@require_shipyard_roles(*RECEIPT_WRITE_ROLES)
@require_admin_or_page_permission("inbound")
@validate_body(ShortageReportRequest)
@with_db
def update_ticket_shortage(ticket_id, validated):
    _context, ok, denied = _check_ticket_access(ticket_id)
    if not ok:
        return denied
    payload = report_ticket_shortage(
        g.db,
        ticket_id=str(ticket_id),
        status=validated.status,
        note=validated.note,
        reported_by=g.current_user["username"],
    )
    return jsonify(payload)


@shipyard_bp.get("/photos/<uuid:photo_id>")
@require_auth
@require_admin_or_page_permission("inbound")
@with_db
def download_shipyard_photo(photo_id):
    photo = get_photo(g.db, photo_id=str(photo_id))
    ok, denied = check_warehouse_access(photo["warehouse_id"])
    if not ok:
        return denied
    if photo["file_bytes"] is None:
        # D-39: the row (and its hash) survive the retention purge, the bytes do
        # not; 410 tells the client "gone on purpose" instead of a 500.
        raise PhotoPurgedError(
            "照片原图已按保留期清理（元数据与哈希仍可查）",
            {"photo_id": photo["photo_id"], "purged_at": photo["purged_at"]},
        )
    return send_file(
        BytesIO(photo["file_bytes"]),
        mimetype=photo["content_type"],
        as_attachment=True,
        download_name=photo["file_name"],
        max_age=0,
    )
