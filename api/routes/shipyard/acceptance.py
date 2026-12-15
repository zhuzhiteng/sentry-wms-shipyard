"""Arrival acceptance sheet upload, OCR archive and lookup endpoints."""

from __future__ import annotations

import uuid
from io import BytesIO

from flask import g, jsonify, request, send_file
from pydantic import ValidationError

from middleware.auth_middleware import (
    check_warehouse_access,
    require_admin_or_page_permission,
    require_auth,
)
from middleware.db import with_db
from schemas.shipyard import AcceptanceSheetRevisionRequest
from services.shipyard.acceptance_sheet_service import (
    compare_acceptance_to_manifest,
    create_acceptance_sheet,
    get_acceptance_sheet,
    get_acceptance_sheet_file,
    list_acceptance_sheets,
    update_acceptance_sheet,
)
from services.shipyard.receipt_exception_service import (
    try_record_acceptance_exception,
)
from utils.uploads import (
    UnsupportedImageError,
    UploadTooLargeError,
    detect_image_content_type,
    ensure_decodable,
    read_upload_bytes,
    safe_upload_name,
)

from . import require_shipyard_roles, shipyard_bp

ACCEPTANCE_WRITE_ROLES = ("SHIPYARD_MANAGER", "RECEIVER")


def _int_arg(value, *, name: str, code: str, default: int | None = None):
    if value is None or value == "":
        if default is not None:
            return default, None
        return None, (jsonify({"error": code, "field": name}), 400)
    try:
        return int(value), None
    except (TypeError, ValueError):
        return None, (
            jsonify(
                {
                    "error": code,
                    "field": name,
                    "message": f"{name} 必须是整数",
                }
            ),
            400,
        )


@shipyard_bp.post("/inbound/acceptance-sheets")
@require_auth
@require_shipyard_roles(*ACCEPTANCE_WRITE_ROLES)
@require_admin_or_page_permission("inbound")
@with_db
def upload_acceptance_sheet():
    if not request.mimetype.startswith("multipart/form-data"):
        return jsonify(
            {
                "error": "unsupported_media_type",
                "message": "请使用 multipart/form-data 上传验收单照片",
            }
        ), 415
    warehouse_id, invalid = _int_arg(
        request.form.get("warehouse_id"),
        name="warehouse_id",
        code="invalid_warehouse_id",
    )
    if invalid is not None:
        return invalid
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "file_required"}), 400

    raw_manifest_id = (request.form.get("manifest_id") or "").strip()
    manifest_id = None
    if raw_manifest_id:
        try:
            manifest_id = str(uuid.UUID(raw_manifest_id))
        except ValueError:
            return jsonify(
                {
                    "error": "invalid_manifest_id",
                    "message": "manifest_id 必须是 UUID",
                }
            ), 400

    try:
        content = read_upload_bytes(uploaded)
        content_type = detect_image_content_type(content)
        ensure_decodable(content, content_type)
    except UploadTooLargeError as exc:
        return jsonify({"error": "file_too_large", "message": str(exc)}), 413
    except UnsupportedImageError as exc:
        return jsonify({"error": "unsupported_file_type", "message": str(exc)}), 415
    if not content:
        return jsonify({"error": "empty_file"}), 400

    payload = create_acceptance_sheet(
        g.db,
        warehouse_id=warehouse_id,
        file_name=safe_upload_name(uploaded.filename, fallback="acceptance-sheet"),
        content_type=content_type,
        content=content,
        uploaded_by=g.current_user["username"],
        manifest_id=manifest_id,
    )
    # D-19: the acceptance sheet is the second entry point of the receipt
    # exception; best-effort so a failure never blocks the upload.
    try_record_acceptance_exception(
        g.db,
        sheet_id=payload["sheet"]["sheet_id"],
        actor=g.current_user["username"],
    )
    return jsonify(payload), 201


def _validation_details(exc: ValidationError) -> list[dict]:
    return [
        {"type": err["type"], "loc": list(err["loc"]), "msg": err["msg"]}
        for err in exc.errors()
    ]


def _not_found():
    # Cross-warehouse lookups must not reveal that the sheet exists.
    return jsonify(
        {"error": "acceptance_sheet_not_found", "message": "验收单不存在"}
    ), 404


@shipyard_bp.get("/inbound/acceptance-sheets")
@require_auth
@require_admin_or_page_permission("inbound")
@with_db
def get_acceptance_sheets():
    warehouse_id, invalid = _int_arg(
        request.args.get("warehouse_id"),
        name="warehouse_id",
        code="invalid_warehouse_id",
    )
    if invalid is not None:
        return invalid
    limit, invalid = _int_arg(
        request.args.get("limit"),
        name="limit",
        code="invalid_pagination",
        default=50,
    )
    if invalid is not None:
        return invalid
    offset, invalid = _int_arg(
        request.args.get("offset"),
        name="offset",
        code="invalid_pagination",
        default=0,
    )
    if invalid is not None:
        return invalid
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        list_acceptance_sheets(
            g.db,
            warehouse_id=warehouse_id,
            limit=limit,
            offset=offset,
        )
    )


@shipyard_bp.get("/inbound/acceptance-sheets/<uuid:sheet_id>")
@require_auth
@require_admin_or_page_permission("inbound")
@with_db
def get_inbound_acceptance_sheet(sheet_id):
    payload = get_acceptance_sheet(g.db, sheet_id=str(sheet_id))
    ok, _denied = check_warehouse_access(payload["sheet"]["warehouse_id"])
    if not ok:
        return _not_found()
    return jsonify(payload)


@shipyard_bp.get("/inbound/acceptance-sheets/<uuid:sheet_id>/file")
@require_auth
@require_admin_or_page_permission("inbound")
@with_db
def download_inbound_acceptance_sheet(sheet_id):
    sheet_file = get_acceptance_sheet_file(g.db, sheet_id=str(sheet_id))
    ok, _denied = check_warehouse_access(sheet_file["warehouse_id"])
    if not ok:
        return _not_found()
    return send_file(
        BytesIO(sheet_file["file_bytes"]),
        mimetype=sheet_file["content_type"],
        as_attachment=True,
        download_name=sheet_file["file_name"],
        max_age=0,
    )


@shipyard_bp.patch("/inbound/acceptance-sheets/<uuid:sheet_id>")
@require_auth
@require_shipyard_roles(*ACCEPTANCE_WRITE_ROLES)
@require_admin_or_page_permission("inbound")
@with_db
def revise_inbound_acceptance_sheet(sheet_id):
    # validate_body() would answer 400; a manual correction is a semantic
    # edit, so this endpoint answers 422 (B18 contract) for every body
    # problem, including unknown keys inside fields/items.
    if request.mimetype != "application/json":
        return jsonify(
            {
                "error": "unsupported_media_type",
                "message": "Content-Type must be application/json",
            }
        ), 415
    raw = request.get_json(silent=True)
    try:
        revision = AcceptanceSheetRevisionRequest.model_validate(
            raw if raw is not None else {}
        )
    except ValidationError as exc:
        return jsonify(
            {"error": "validation_error", "details": _validation_details(exc)}
        ), 422

    current = get_acceptance_sheet(g.db, sheet_id=str(sheet_id))
    warehouse_id = current["sheet"]["warehouse_id"]
    ok, _denied = check_warehouse_access(warehouse_id)
    if not ok:
        return _not_found()

    payload = update_acceptance_sheet(
        g.db,
        sheet_id=str(sheet_id),
        warehouse_id=warehouse_id,
        fields=revision.fields,
        items=revision.items,
        note=revision.revision_note,
        revised_by=g.current_user["username"],
    )
    # D-19: a correction upserts the MATERIAL rows of the manifest exception.
    try_record_acceptance_exception(
        g.db,
        sheet_id=str(sheet_id),
        actor=g.current_user["username"],
    )
    return jsonify(payload)


@shipyard_bp.get("/inbound/acceptance-sheets/<uuid:sheet_id>/differences")
@require_auth
@require_admin_or_page_permission("inbound")
@with_db
def get_inbound_acceptance_sheet_differences(sheet_id):
    current = get_acceptance_sheet(g.db, sheet_id=str(sheet_id))
    warehouse_id = current["sheet"]["warehouse_id"]
    ok, _denied = check_warehouse_access(warehouse_id)
    if not ok:
        return _not_found()
    return jsonify(
        compare_acceptance_to_manifest(
            g.db,
            sheet_id=str(sheet_id),
            warehouse_id=warehouse_id,
        )
    )
