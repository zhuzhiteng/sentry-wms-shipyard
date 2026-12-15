"""Inbound manifest drag-in parsing, review and confirmation."""

from __future__ import annotations

from datetime import date
from io import BytesIO

from flask import g, jsonify, request, send_file

from middleware.auth_middleware import (
    check_warehouse_access,
    require_admin_or_page_permission,
    require_auth,
)
from middleware.db import with_db
from schemas.shipyard import (
    ConfirmInboundManifestRequest,
    VoidInboundManifestRequest,
)
from services.shipyard.manifest_parser import ManifestParseError
from services.shipyard.manifest_service import (
    confirm_manifest,
    create_manifest_preview,
    get_manifest_file,
    get_manifest_payload,
    inbound_arrival_summary,
    list_manifests,
    void_manifest,
)
from services.shipyard.ticket_move_service import list_receiving_bins
from utils.uploads import (
    UploadTooLargeError,
    read_upload_bytes,
    safe_upload_name,
)
from utils.validation import validate_body

from . import require_shipyard_roles, shipyard_bp

MANIFEST_EDIT_ROLES = ("SHIPYARD_MANAGER",)

RECEIVING_BINS_ROLES = ("RECEIVER", "SHIPYARD_MANAGER")

XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@shipyard_bp.get("/inbound/manifests")
@require_auth
@require_admin_or_page_permission("inbound")
@with_db
def get_inbound_manifests():
    try:
        warehouse_id = int(request.args.get("warehouse_id", ""))
        limit = int(request.args.get("limit", "50"))
    except (TypeError, ValueError):
        return jsonify({"error": "warehouse_id and limit must be integers"}), 400
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(list_manifests(g.db, warehouse_id=warehouse_id, limit=limit))


@shipyard_bp.get("/inbound/summary")
@require_auth
@require_admin_or_page_permission("inbound")
@with_db
def get_inbound_summary():
    try:
        warehouse_id = int(request.args.get("warehouse_id", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "warehouse_id must be an integer"}), 400
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(inbound_arrival_summary(g.db, warehouse_id=warehouse_id))


@shipyard_bp.get("/inbound/receiving-bins")
@require_auth
@require_shipyard_roles(*RECEIVING_BINS_ROLES)
@require_admin_or_page_permission("inbound")
@with_db
def get_inbound_receiving_bins():
    """Active bins a receiver can put cargo into (B43).

    The receiver has the ``inbound`` page key but not ``inventory``, so
    the inventory bin list stays closed to them; this endpoint offers
    the same active-bin data under the inbound permission instead.
    """

    try:
        warehouse_id = int(request.args.get("warehouse_id", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "invalid_warehouse_id"}), 400
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(list_receiving_bins(g.db, warehouse_id=warehouse_id))


@shipyard_bp.post("/inbound/manifests/preview")
@require_auth
@require_shipyard_roles(*MANIFEST_EDIT_ROLES)
@require_admin_or_page_permission("inbound")
@with_db
def preview_inbound_manifest():
    if not request.mimetype.startswith("multipart/form-data"):
        return jsonify(
            {
                "error": "unsupported_media_type",
                "message": "请使用 multipart/form-data 上传 Excel 清单",
            }
        ), 415

    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "file_required"}), 400
    source_file_name = safe_upload_name(
        uploaded.filename,
        fallback="manifest.xlsx",
    )
    if not source_file_name.lower().endswith(".xlsx"):
        return jsonify(
            {
                "error": "unsupported_file_type",
                "message": "首期仅接受 .xlsx 发货清单",
            }
        ), 415

    try:
        warehouse_id = int(request.form.get("warehouse_id", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "warehouse_id is required"}), 400
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied

    raw_expected_arrival = (request.form.get("expected_arrival_date") or "").strip()
    expected_arrival_date = None
    if raw_expected_arrival:
        try:
            expected_arrival_date = date.fromisoformat(raw_expected_arrival)
        except ValueError:
            return jsonify(
                {
                    "error": "invalid_expected_arrival_date",
                    "message": "预计到货日期格式必须为 YYYY-MM-DD",
                }
            ), 400

    try:
        content = read_upload_bytes(uploaded)
    except UploadTooLargeError as exc:
        return jsonify({"error": "file_too_large", "message": str(exc)}), 413
    if not content:
        return jsonify({"error": "empty_file"}), 400
    try:
        payload = create_manifest_preview(
            g.db,
            warehouse_id=warehouse_id,
            manifest_no=request.form.get("manifest_no"),
            source_file_name=source_file_name,
            content_type=XLSX_CONTENT_TYPE,
            content=content,
            manufacturer_name=request.form.get("manufacturer_name"),
            created_by=g.current_user["username"],
            expected_arrival_date=expected_arrival_date,
        )
    except ManifestParseError as exc:
        return jsonify(
            {
                "error": "manifest_parse_failed",
                "message": str(exc),
                "diagnostics": exc.diagnostics,
            }
        ), 422
    return jsonify(payload), 201


@shipyard_bp.get("/inbound/manifests/<uuid:manifest_id>")
@require_auth
@require_admin_or_page_permission("inbound")
@with_db
def get_inbound_manifest(manifest_id):
    payload = get_manifest_payload(g.db, str(manifest_id))
    ok, denied = check_warehouse_access(payload["manifest"]["warehouse_id"])
    if not ok:
        return denied
    return jsonify(payload)


@shipyard_bp.get("/inbound/manifests/<uuid:manifest_id>/file")
@require_auth
@require_admin_or_page_permission("inbound")
@with_db
def download_inbound_manifest_file(manifest_id):
    manifest_file = get_manifest_file(g.db, manifest_id=str(manifest_id))
    ok, denied = check_warehouse_access(manifest_file["warehouse_id"])
    if not ok:
        return denied
    return send_file(
        BytesIO(manifest_file["file_bytes"]),
        mimetype=manifest_file["content_type"],
        as_attachment=True,
        download_name=manifest_file["file_name"],
        max_age=0,
    )


@shipyard_bp.post("/inbound/manifests/<uuid:manifest_id>/confirm")
@require_auth
@require_shipyard_roles(*MANIFEST_EDIT_ROLES)
@require_admin_or_page_permission("inbound")
@validate_body(ConfirmInboundManifestRequest)
@with_db
def confirm_inbound_manifest(manifest_id, validated):
    del validated
    current = get_manifest_payload(g.db, str(manifest_id))
    ok, denied = check_warehouse_access(current["manifest"]["warehouse_id"])
    if not ok:
        return denied
    payload = confirm_manifest(
        g.db,
        manifest_id=str(manifest_id),
        confirmed_by=g.current_user["username"],
    )
    return jsonify(payload)


@shipyard_bp.post("/inbound/manifests/<uuid:manifest_id>/void")
@require_auth
@require_shipyard_roles(*MANIFEST_EDIT_ROLES)
@require_admin_or_page_permission("inbound")
@validate_body(VoidInboundManifestRequest)
@with_db
def void_inbound_manifest(manifest_id, validated):
    current = get_manifest_payload(g.db, str(manifest_id))
    ok, denied = check_warehouse_access(current["manifest"]["warehouse_id"])
    if not ok:
        return denied
    payload = void_manifest(
        g.db,
        manifest_id=str(manifest_id),
        reason=validated.reason,
        voided_by=g.current_user["username"],
    )
    return jsonify(payload)
