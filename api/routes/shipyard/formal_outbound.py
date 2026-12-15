"""Formal shipyard outbound import, mobile tasks and loading confirmation."""

from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO

from flask import g, jsonify, request, send_file
from pydantic import ValidationError

from middleware.auth_middleware import (
    check_warehouse_access,
    require_admin_or_page_permission,
    require_auth,
)
from middleware.db import with_db
from schemas.shipyard import (
    ConfirmOutboundLoadingRequest,
    ConfirmOutboundManifestRequest,
    ConfirmOutboundTaskRequest,
    CreateOutboundReturnRequest,
    ManualOutboundManifestRequest,
    UnloadOutboundOrderRequest,
    VoidInboundManifestRequest,
)
from services.shipyard.errors import (
    OutboundExceptionRoleError,
    OutboundManifestNoConflictError,
    OutboundManifestStateError,
    PhotoPurgedError,
    WarehouseNotFoundError,
)
from services.shipyard.outbound_handover_service import create_handover
from services.shipyard.outbound_manifest_parser import (
    OutboundManifestParseError,
)
from services.shipyard.outbound_manifest_service import (
    confirm_outbound_manifest,
    create_manual_outbound_manifest,
    create_outbound_manifest_preview,
    get_outbound_manifest_file,
    get_outbound_manifest_payload,
    get_outbound_order_payload,
    list_outbound_manifests,
    list_outbound_orders,
    void_outbound_manifest,
)
from services.shipyard.outbound_return_service import create_outbound_return
from services.shipyard.outbound_turnover_service import (
    EXCEPTION_PHOTO_KINDS,
    OUTBOUND_EXCEPTION_ROLES,
    confirm_outbound_loading,
    confirm_outbound_task,
    get_outbound_photo,
    get_outbound_task_context,
    recognize_outbound_label_photo,
    save_outbound_task_photo,
    unload_outbound_loading,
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

XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
OUTBOUND_PAGE = "shipyard-outbound"
FORMAL_OUTBOUND_EDIT_ROLES = ("SHIPYARD_MANAGER",)
FORMAL_OUTBOUND_MOBILE_ROLES = ("SHIPYARD_MANAGER", "OUTBOUND")


def _limit() -> int:
    try:
        return max(1, min(int(request.args.get("limit", "50")), 200))
    except ValueError as exc:
        raise ValueError("limit must be an integer") from exc


@shipyard_bp.get("/outbound/formal-manifests")
@require_auth
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def get_formal_outbound_manifests():
    try:
        warehouse_id = int(request.args.get("warehouse_id", ""))
        limit = _limit()
    except (TypeError, ValueError):
        return jsonify({"error": "warehouse_id and limit must be integers"}), 400
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        list_outbound_manifests(
            g.db,
            warehouse_id=warehouse_id,
            limit=limit,
        )
    )


@shipyard_bp.post("/outbound/formal-manifests/preview")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_EDIT_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def preview_formal_outbound_manifest():
    if not request.mimetype.startswith("multipart/form-data"):
        return jsonify(
            {
                "error": "unsupported_media_type",
                "message": "请使用 multipart/form-data 上传正式出库清单",
            }
        ), 415
    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "file_required"}), 400
    source_file_name = safe_upload_name(
        uploaded.filename,
        fallback="shipyard-outbound.xlsx",
    )
    if not source_file_name.lower().endswith(".xlsx"):
        return jsonify(
            {
                "error": "unsupported_file_type",
                "message": "首期仅接受 .xlsx 正式出库清单",
            }
        ), 415
    try:
        warehouse_id = int(request.form.get("warehouse_id", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "warehouse_id is required"}), 400
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    try:
        content = read_upload_bytes(uploaded)
    except UploadTooLargeError as exc:
        return jsonify({"error": "file_too_large", "message": str(exc)}), 413
    if not content:
        return jsonify({"error": "empty_file"}), 400
    try:
        payload = create_outbound_manifest_preview(
            g.db,
            warehouse_id=warehouse_id,
            manifest_no=request.form.get("manifest_no"),
            factory_shipment_no=request.form.get("factory_shipment_no"),
            source_file_name=source_file_name,
            content_type=XLSX_CONTENT_TYPE,
            content=content,
            created_by=g.current_user["username"],
        )
    except OutboundManifestParseError as exc:
        return jsonify(
            {
                "error": "outbound_manifest_parse_failed",
                "message": str(exc),
                "diagnostics": exc.diagnostics,
            }
        ), 422
    except OutboundManifestStateError as exc:
        if exc.details.get("error_code") == "FACTORY_SHIPMENT_NO_REQUIRED":
            return jsonify(
                {
                    "error": "factory_shipment_no_required",
                    "message": "清单未提供船厂出货单号，请在页面上补充",
                }
            ), 422
        raise
    return jsonify(payload), 201


def _invalid_warehouse_id(message: str):
    return jsonify(
        {"error": "invalid_warehouse_id", "field": "warehouse_id", "message": message}
    ), 400


def _validation_details(exc: ValidationError) -> list[dict]:
    return [
        {"type": error["type"], "loc": list(error["loc"]), "msg": error["msg"]}
        for error in exc.errors()
    ]


@shipyard_bp.post("/outbound/manual-manifests")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_EDIT_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def create_formal_outbound_manual_manifest():
    # validate_body() would answer 400 and cannot express the 409 below, so the
    # manual entry point validates by hand: 422 validation_error like B18,
    # 400 invalid_warehouse_id, 409 outbound_manifest_no_conflict.
    if request.mimetype != "application/json":
        return jsonify(
            {
                "error": "unsupported_media_type",
                "message": "Content-Type must be application/json",
            }
        ), 415
    raw = request.get_json(silent=True)
    if not isinstance(raw, dict):
        raw = {}
    raw_warehouse = raw.get("warehouse_id")
    if (
        raw_warehouse is None
        or isinstance(raw_warehouse, bool)
        or (isinstance(raw_warehouse, str) and not raw_warehouse.strip())
    ):
        return _invalid_warehouse_id("warehouse_id 为必填项")
    try:
        body = ManualOutboundManifestRequest.model_validate(raw)
    except ValidationError as exc:
        if any(error["loc"] == ("warehouse_id",) for error in exc.errors()):
            return _invalid_warehouse_id("warehouse_id 必须是整数")
        return jsonify(
            {
                "error": "validation_error",
                "details": _validation_details(exc),
            }
        ), 422
    # D-29: the pair is given together or not at all. Answering 400 here keeps
    # the "no parent" request byte-compatible with the pre-B46 contract.
    if body.parent_manifest_id is None and body.change_reason is not None:
        return jsonify(
            {
                "error": "change_reason_requires_parent_manifest",
                "message": "change_reason 只在从既有清单派生变更单时使用",
            }
        ), 400
    if body.parent_manifest_id is not None and body.change_reason is None:
        return jsonify(
            {
                "error": "change_reason_required",
                "message": "从既有清单派生变更单必须填写变更原因",
            }
        ), 400
    ok, denied = check_warehouse_access(body.warehouse_id)
    if not ok:
        return denied
    try:
        payload = create_manual_outbound_manifest(
            g.db,
            warehouse_id=body.warehouse_id,
            factory_shipment_no=body.factory_shipment_no,
            manifest_no=body.manifest_no,
            lines=body.lines,
            created_by=g.current_user["username"],
            parent_manifest_id=(
                str(body.parent_manifest_id)
                if body.parent_manifest_id is not None
                else None
            ),
            change_reason=body.change_reason,
        )
    except WarehouseNotFoundError:
        return _invalid_warehouse_id("仓库不存在或已停用")
    except OutboundManifestNoConflictError as exc:
        return jsonify(
            {
                "error": exc.code,
                "message": exc.message,
                "manifest_id": exc.details.get("manifest_id"),
            }
        ), 409
    return jsonify(payload), 201


@shipyard_bp.get("/outbound/formal-manifests/<uuid:manifest_id>")
@require_auth
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def get_formal_outbound_manifest(manifest_id):
    payload = get_outbound_manifest_payload(g.db, manifest_id=str(manifest_id))
    ok, denied = check_warehouse_access(payload["manifest"]["warehouse_id"])
    if not ok:
        return denied
    return jsonify(payload)


@shipyard_bp.get("/outbound/formal-manifests/<uuid:manifest_id>/file")
@require_auth
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def download_formal_outbound_manifest(manifest_id):
    payload = get_outbound_manifest_file(g.db, manifest_id=str(manifest_id))
    ok, denied = check_warehouse_access(payload["warehouse_id"])
    if not ok:
        return denied
    return send_file(
        BytesIO(payload["file_bytes"]),
        mimetype=payload["content_type"],
        as_attachment=True,
        download_name=payload["file_name"],
        max_age=0,
    )


@shipyard_bp.post("/outbound/formal-manifests/<uuid:manifest_id>/confirm")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_EDIT_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@validate_body(ConfirmOutboundManifestRequest)
@with_db
def confirm_formal_outbound_manifest(manifest_id, validated):
    del validated
    current = get_outbound_manifest_payload(g.db, manifest_id=str(manifest_id))
    ok, denied = check_warehouse_access(current["manifest"]["warehouse_id"])
    if not ok:
        return denied
    payload = confirm_outbound_manifest(
        g.db,
        manifest_id=str(manifest_id),
        confirmed_by=g.current_user["username"],
    )
    return jsonify(payload)


@shipyard_bp.post("/outbound/formal-manifests/<uuid:manifest_id>/void")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_EDIT_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@validate_body(VoidInboundManifestRequest)
@with_db
def void_formal_outbound_manifest(manifest_id, validated):
    current = get_outbound_manifest_payload(g.db, manifest_id=str(manifest_id))
    ok, denied = check_warehouse_access(current["manifest"]["warehouse_id"])
    if not ok:
        return denied
    payload = void_outbound_manifest(
        g.db,
        manifest_id=str(manifest_id),
        reason=validated.reason,
        voided_by=g.current_user["username"],
    )
    return jsonify(payload)


@shipyard_bp.get("/outbound/orders")
@require_auth
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def get_formal_outbound_orders():
    try:
        warehouse_id = int(request.args.get("warehouse_id", ""))
        limit = _limit()
    except (TypeError, ValueError):
        return jsonify({"error": "warehouse_id and limit must be integers"}), 400
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        list_outbound_orders(
            g.db,
            warehouse_id=warehouse_id,
            limit=limit,
        )
    )


@shipyard_bp.get("/outbound/orders/<uuid:outbound_order_id>")
@require_auth
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def get_formal_outbound_order(outbound_order_id):
    payload = get_outbound_order_payload(
        g.db,
        outbound_order_id=str(outbound_order_id),
    )
    ok, denied = check_warehouse_access(payload["order"]["warehouse_id"])
    if not ok:
        return denied
    return jsonify(payload)


@shipyard_bp.get("/outbound/mobile/orders")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_MOBILE_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def get_mobile_outbound_orders():
    try:
        warehouse_id = int(request.args.get("warehouse_id", ""))
        limit = _limit()
    except (TypeError, ValueError):
        return jsonify({"error": "warehouse_id and limit must be integers"}), 400
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        list_outbound_orders(
            g.db,
            warehouse_id=warehouse_id,
            limit=limit,
        )
    )


@shipyard_bp.get("/outbound/mobile/orders/<uuid:outbound_order_id>")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_MOBILE_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def get_mobile_outbound_order(outbound_order_id):
    payload = get_outbound_order_payload(
        g.db,
        outbound_order_id=str(outbound_order_id),
    )
    ok, denied = check_warehouse_access(payload["order"]["warehouse_id"])
    if not ok:
        return denied
    return jsonify(payload)


@shipyard_bp.post("/outbound/tasks/<uuid:task_id>/label-recognition")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_MOBILE_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def recognize_outbound_label(task_id):
    if not request.mimetype.startswith("multipart/form-data"):
        return jsonify(
            {
                "error": "unsupported_media_type",
                "message": "请使用 multipart/form-data 上传吊牌照片",
            }
        ), 415
    context = get_outbound_task_context(g.db, str(task_id))
    ok, denied = check_warehouse_access(context.warehouse_id)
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
    payload = recognize_outbound_label_photo(
        g.db,
        task_id=str(task_id),
        file_name=safe_upload_name(uploaded.filename, fallback="pallet-label"),
        content_type=content_type,
        content=content,
        uploaded_by=g.current_user["username"],
    )
    return jsonify(payload), 201


@shipyard_bp.post("/outbound/tasks/<uuid:task_id>/exception-photos")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_MOBILE_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def upload_outbound_exception_photo(task_id):
    """Upload one of the three photos that release an exception pallet (D-31).

    Kept separate from the label-recognition endpoint because these photos have
    no OCR step: they only prove what the pallet looked like (PALLET), where it
    was (AREA) and why it could not be scanned (EXCEPTION).
    """
    if not request.mimetype.startswith("multipart/form-data"):
        return jsonify(
            {
                "error": "unsupported_media_type",
                "message": "请使用 multipart/form-data 上传异常照片",
            }
        ), 415
    context = get_outbound_task_context(g.db, str(task_id))
    ok, denied = check_warehouse_access(context.warehouse_id)
    if not ok:
        return denied
    photo_kind = (request.form.get("photo_kind") or "").strip().upper()
    if photo_kind not in EXCEPTION_PHOTO_KINDS:
        return jsonify(
            {
                "error": "invalid_photo_kind",
                "message": "照片类型必须是 PALLET、AREA 或 EXCEPTION",
                "allowed_photo_kinds": list(EXCEPTION_PHOTO_KINDS),
            }
        ), 400
    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "file_required"}), 400
    tag_suffix = (request.form.get("tag_suffix") or "").strip() or None
    try:
        content = read_upload_bytes(uploaded)
        content_type = detect_image_content_type(content)
        ensure_decodable(content, content_type)
    except UploadTooLargeError as exc:
        return jsonify({"error": "file_too_large", "message": str(exc)}), 413
    except UnsupportedImageError as exc:
        return jsonify({"error": "unsupported_file_type", "message": str(exc)}), 415
    payload = save_outbound_task_photo(
        g.db,
        task_id=str(task_id),
        tag_suffix=tag_suffix,
        file_name=safe_upload_name(
            uploaded.filename,
            fallback=f"outbound-{photo_kind.lower()}",
        ),
        content_type=content_type,
        content=content,
        uploaded_by=g.current_user["username"],
        photo_kind=photo_kind,
        # D-35: the three exception photos carry the burned-in provenance
        # watermark; the plain label-recognition upload above does not.
        watermark=True,
    )
    photo = payload["photo"]
    return jsonify(
        {
            "photo": {
                "photo_id": photo["photo_id"],
                "photo_kind": photo["photo_kind"],
                "tag_suffix": photo["tag_suffix"],
            }
        }
    ), 201


@shipyard_bp.post("/outbound/tasks/<uuid:task_id>/confirm")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_MOBILE_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@validate_body(ConfirmOutboundTaskRequest)
@with_db
def confirm_shipyard_outbound_task(task_id, validated):
    if not validated.pallets and not validated.exceptions:
        return jsonify(
            {
                "error": "outbound_evidence_required",
                "message": "必须提交正常托盘或异常托盘中的至少一项",
            }
        ), 400
    # D-31: check the role before touching the task, so an OUTBOUND operator
    # cannot probe task ids through exception submissions.
    if (
        validated.exceptions
        and g.current_user.get("role") not in OUTBOUND_EXCEPTION_ROLES
    ):
        raise OutboundExceptionRoleError(
            "异常出库只能由主管发起",
            {
                "required_roles": list(OUTBOUND_EXCEPTION_ROLES),
                "role": g.current_user.get("role"),
            },
        )
    context = get_outbound_task_context(g.db, str(task_id))
    ok, denied = check_warehouse_access(context.warehouse_id)
    if not ok:
        return denied
    payload = confirm_outbound_task(
        g.db,
        task_id=str(task_id),
        validated=validated,
        outbound_by=g.current_user["username"],
        actor_role=g.current_user.get("role"),
    )
    return jsonify(payload)


@shipyard_bp.post("/outbound/orders/<uuid:outbound_order_id>/loading")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_MOBILE_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@validate_body(ConfirmOutboundLoadingRequest)
@with_db
def confirm_shipyard_loading(outbound_order_id, validated):
    current = get_outbound_order_payload(
        g.db,
        outbound_order_id=str(outbound_order_id),
    )
    ok, denied = check_warehouse_access(current["order"]["warehouse_id"])
    if not ok:
        return denied
    payload = confirm_outbound_loading(
        g.db,
        outbound_order_id=str(outbound_order_id),
        validated=validated,
        loaded_by=g.current_user["username"],
    )
    return jsonify(payload)


@shipyard_bp.post("/outbound/orders/<uuid:outbound_order_id>/unload")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_EDIT_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@validate_body(UnloadOutboundOrderRequest)
@with_db
def unload_shipyard_outbound_order(outbound_order_id, validated):
    current = get_outbound_order_payload(
        g.db,
        outbound_order_id=str(outbound_order_id),
    )
    ok, denied = check_warehouse_access(current["order"]["warehouse_id"])
    if not ok:
        return denied
    return jsonify(
        unload_outbound_loading(
            g.db,
            outbound_order_id=str(outbound_order_id),
            reason=validated.reason,
            unloaded_by=g.current_user["username"],
        )
    )


@shipyard_bp.post("/outbound/orders/<uuid:outbound_order_id>/returns")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_EDIT_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@validate_body(CreateOutboundReturnRequest)
@with_db
def create_shipyard_outbound_return(outbound_order_id, validated):
    # D-27: the return lives on the order detail page, but only the ticket
    # moves -- the order, loading confirmation, task and pallets stay as they
    # are, so the warehouse check has to go through the order header.
    current = get_outbound_order_payload(
        g.db,
        outbound_order_id=str(outbound_order_id),
    )
    ok, denied = check_warehouse_access(current["order"]["warehouse_id"])
    if not ok:
        return denied
    return jsonify(
        create_outbound_return(
            g.db,
            outbound_order_id=str(outbound_order_id),
            validated=validated,
            returned_by=g.current_user["username"],
        )
    )


@shipyard_bp.post("/outbound/orders/<uuid:outbound_order_id>/handovers")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_MOBILE_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def create_shipyard_outbound_handover(outbound_order_id):
    """Record the receiver's signature for a loaded order (回单签收, D-36).

    The photo is optional: the signature itself is the fact, the photo of the
    signed paper is the evidence. D-36 allows repeated back-fill, so a second
    call simply adds another handover instead of conflicting with the first.
    """
    if not request.mimetype.startswith("multipart/form-data"):
        return jsonify(
            {
                "error": "unsupported_media_type",
                "message": "请使用 multipart/form-data 提交签收",
            }
        ), 415

    current = get_outbound_order_payload(
        g.db,
        outbound_order_id=str(outbound_order_id),
    )
    ok, denied = check_warehouse_access(current["order"]["warehouse_id"])
    if not ok:
        return denied

    received_by = (request.form.get("received_by") or "").strip()
    if not received_by:
        return jsonify(
            {
                "error": "received_by_required",
                "message": "签收人不能为空",
            }
        ), 400
    if len(received_by) > 100:
        return jsonify(
            {
                "error": "received_by_too_long",
                "message": "签收人最长 100 个字符",
            }
        ), 400

    note = (request.form.get("note") or "").strip() or None
    if note is not None and len(note) > 500:
        return jsonify(
            {
                "error": "note_too_long",
                "message": "备注最长 500 个字符",
            }
        ), 400

    received_at_raw = (request.form.get("received_at") or "").strip()
    try:
        received_at = _parse_received_at(received_at_raw) if received_at_raw else None
    except ValueError:
        return jsonify(
            {
                "error": "invalid_received_at",
                "message": "received_at 必须是 ISO8601 时间，例如 2026-12-14T15:00:00+08:00",
            }
        ), 400

    # B62: the same decodability gate as every other photo upload, so an
    # unparseable image is rejected before anything is written (415).
    upload = None
    uploaded = request.files.get("file")
    if uploaded is not None and uploaded.filename:
        try:
            content = read_upload_bytes(uploaded)
            content_type = detect_image_content_type(content)
            ensure_decodable(content, content_type)
        except UploadTooLargeError as exc:
            return jsonify({"error": "file_too_large", "message": str(exc)}), 413
        except UnsupportedImageError as exc:
            return jsonify({"error": "unsupported_file_type", "message": str(exc)}), 415
        upload = {
            "content": content,
            "content_type": content_type,
            "file_name": safe_upload_name(
                uploaded.filename,
                fallback="outbound-handover",
            ),
        }

    return jsonify(
        create_handover(
            g.db,
            outbound_order_id=str(outbound_order_id),
            received_by=received_by,
            received_at=received_at,
            note=note,
            upload=upload,
            created_by=g.current_user["username"],
        )
    ), 201


def _parse_received_at(value: str) -> datetime:
    """Parse the optional ISO8601 `received_at` form field.

    A trailing `Z` is normalised to `+00:00` (Python 3.11 accepts both, but the
    explicit form keeps the intent readable). A value *without* an offset is
    read as UTC: the server cannot know which plant the phone stands in, and
    guessing a local zone would silently shift the timestamp. Clients should
    send an offset, which the document example does.
    """
    normalised = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    parsed = datetime.fromisoformat(normalised)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


@shipyard_bp.get("/outbound/photos/<uuid:photo_id>")
@require_auth
@require_shipyard_roles(*FORMAL_OUTBOUND_MOBILE_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def download_outbound_photo(photo_id):
    photo = get_outbound_photo(g.db, photo_id=str(photo_id))
    ok, denied = check_warehouse_access(photo["warehouse_id"])
    if not ok:
        return denied
    if photo["file_bytes"] is None:
        # D-39: bytes cleared by the retention purge; the row and hash remain.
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
