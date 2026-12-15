"""Whole-ticket outbound scan, photo evidence, stock depletion and loading."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg2.extras import Json
from sqlalchemy import text

from constants import (
    ACTION_SHIPYARD_OUTBOUND_EXCEPTION,
    ACTION_SHIPYARD_OUTBOUND_LOADED,
    ACTION_SHIPYARD_OUTBOUND_UNLOADED,
    ACTION_SHIPYARD_TICKET_OUTBOUND,
    SHIPYARD_LABEL_RECOGNITION_FAILED,
    SHIPYARD_LABEL_RECOGNITION_MATCHED,
    SHIPYARD_LABEL_RECOGNITION_NEEDS_REVIEW,
    SHIPYARD_LEDGER_OUTBOUND,
    SHIPYARD_OUTBOUND_LINE_ALLOCATED,
    SHIPYARD_OUTBOUND_LINE_OUTBOUND,
    SHIPYARD_OUTBOUND_LINE_SHORTAGE,
    SHIPYARD_OUTBOUND_ORDER_LOADED,
    SHIPYARD_OUTBOUND_ORDER_OUTBOUND,
    SHIPYARD_OUTBOUND_ORDER_PARTIAL,
    SHIPYARD_OUTBOUND_ORDER_PENDING,
    SHIPYARD_OUTBOUND_TASK_OUTBOUND,
    SHIPYARD_OUTBOUND_TASK_PENDING,
    SHIPYARD_PALLET_OUTBOUND,
    SHIPYARD_PALLET_STORED,
    SHIPYARD_PHOTO_AREA,
    SHIPYARD_PHOTO_EXCEPTION,
    SHIPYARD_PHOTO_PALLET,
    SHIPYARD_TICKET_ALLOCATED,
    SHIPYARD_TICKET_OUTBOUND,
)
from services.audit_service import write_audit_log
from services.shipyard.errors import (
    OcrProviderError,
    OcrUnavailableError,
    OutboundExceptionEvidenceError,
    OutboundExceptionRoleError,
    OutboundOrderNotFoundError,
    OutboundOrderNotLoadedError,
    OutboundStateError,
    OutboundTaskNotFoundError,
    OutboundValidationError,
    PhotoNotFoundError,
    PhotoValidationError,
)
from services.shipyard.label_ocr import recognize_label_image
from services.shipyard.label_recognition_service import (
    append_required_field_mismatches,
    fields_scan_view,
    load_label_recognition,
    recognition_scan_view,
    save_label_recognition,
)
from services.shipyard.outbound_manifest_service import (
    get_outbound_order_payload,
)
from services.shipyard.photo_watermark import watermark_photo
from utils.uploads import MAX_UPLOAD_BYTES

ALLOWED_PHOTO_CONTENT_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
}

# D-31: only a manager (ADMIN keeps full access) may release exception pallets.
OUTBOUND_EXCEPTION_ROLES = ("SHIPYARD_MANAGER", "ADMIN")
EXCEPTION_PHOTO_KINDS = (
    SHIPYARD_PHOTO_PALLET,
    SHIPYARD_PHOTO_AREA,
    SHIPYARD_PHOTO_EXCEPTION,
)


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _decimal_text(value: Any) -> str:
    return format(Decimal(value), "f")


def _normalized(value: str | None) -> str:
    return (value or "").strip().casefold()


def _normalize_suffix(value: str | None) -> str | None:
    text = (value or "").strip()
    if re.fullmatch(r"[1-9]\d*-[1-9]\d*", text):
        return text
    return None


def _scan_payload(scan) -> dict[str, Any]:
    if hasattr(scan, "model_dump"):
        return scan.model_dump(mode="json")
    return {
        "tag_suffix": scan.tag_suffix,
        "label_recognition_id": getattr(scan, "label_recognition_id", None),
        "ship_no": scan.ship_no,
        "engineering_no": scan.engineering_no,
        "production_drawing_no": scan.production_drawing_no,
        "material_code": getattr(scan, "material_code", None),
        "item_name": getattr(scan, "item_name", None),
        "batch_no": scan.batch_no,
        "label_quantity": (
            _decimal_text(scan.label_quantity)
            if scan.label_quantity is not None
            else None
        ),
    }


def _task_context(db, task_id: str, *, for_update: bool = False):
    lock = "FOR UPDATE OF t, c, o" if for_update else ""
    return db.execute(
        text(
            f"""
            SELECT t.task_id, t.task_no, t.outbound_order_id,
                   t.order_line_id, t.ticket_id, t.planned_quantity,
                   t.expected_pallet_count, t.expected_tag_suffixes,
                   t.location_path_snapshot, t.material_snapshot,
                   t.status, t.created_at,
                   im.warehouse_id, c.on_hand_quantity, c.status
                       AS ticket_status, c.assigned_bin_id,
                   c.stock_lot_number,
                   o.outbound_order_no, o.factory_shipment_no,
                   o.status AS order_status,
                   l.source_row_no, l.ticket_no, l.ship_no,
                   l.engineering_no, l.production_drawing_no,
                   l.manufacturer_name, l.material_code, l.item_name,
                   l.item_spec, l.demand_quantity, l.unit,
                   l.allocated_quantity, l.fulfilled_quantity,
                   b.bin_code, z.zone_code, z.zone_name
              FROM shipyard_outbound_tasks t
              JOIN shipyard_outbound_orders o
                ON o.outbound_order_id = t.outbound_order_id
              JOIN shipyard_outbound_order_lines l
                ON l.order_line_id = t.order_line_id
              JOIN shipyard_cargo_tickets c
                ON c.ticket_id = t.ticket_id
              JOIN shipyard_inbound_lines il
                ON il.line_id = c.inbound_line_id
              JOIN shipyard_inbound_manifests im
                ON im.manifest_id = il.manifest_id
              JOIN bins b ON b.bin_id = c.assigned_bin_id
              LEFT JOIN zones z ON z.zone_id = b.zone_id
             WHERE t.task_id = :task_id
             {lock}
            """  # nosec B608
        ),
        {"task_id": task_id},
    ).fetchone()


def get_outbound_task_context(db, task_id: str):
    context = _task_context(db, task_id)
    if context is None:
        raise OutboundTaskNotFoundError("出库任务不存在")
    return context


def _task_pallets(db, ticket_id: str, *, for_update: bool = False):
    lock = "FOR UPDATE" if for_update else ""
    return db.execute(
        text(
            f"""
            SELECT pallet_id, ticket_id, tag_suffix, factory_pallet_no,
                   installation_pallet_no, batch_no, status
              FROM shipyard_pallet_units
             WHERE ticket_id = :ticket_id
             ORDER BY tag_suffix NULLS FIRST, pallet_id
             {lock}
            """  # nosec B608
        ),
        {"ticket_id": ticket_id},
    ).fetchall()


def _ensure_task_pending(context) -> None:
    if context.status != SHIPYARD_OUTBOUND_TASK_PENDING:
        raise OutboundStateError(
            "当前出库任务已经完成或进入异常",
            {"task_id": str(context.task_id), "status": context.status},
        )
    if context.ticket_status != SHIPYARD_TICKET_ALLOCATED:
        raise OutboundStateError(
            "当前票货不是已分配待出库状态",
            {
                "ticket_id": str(context.ticket_id),
                "status": context.ticket_status,
            },
        )
    if context.on_hand_quantity <= 0:
        raise OutboundStateError(
            "当前票货没有可用库存",
            {"ticket_id": str(context.ticket_id)},
        )


def _field_mismatches(context, scan) -> list[dict[str, Any]]:
    expected = (
        ("ship_no", context.ship_no, scan.ship_no),
        ("engineering_no", context.engineering_no, scan.engineering_no),
        (
            "production_drawing_no",
            context.production_drawing_no,
            scan.production_drawing_no,
        ),
        ("material_code", context.material_code, scan.material_code),
        ("item_name", context.item_name, scan.item_name),
        ("item_spec", context.item_spec, scan.item_spec),
        (
            "label_quantity",
            context.planned_quantity,
            scan.label_quantity,
        ),
    )
    mismatches = []
    for field, expected_value, actual_value in expected:
        if actual_value is None:
            continue
        if field == "item_spec" and not str(expected_value or "").strip():
            continue
        if field == "label_quantity":
            matches = Decimal(expected_value) == Decimal(actual_value)
        else:
            matches = _normalized(str(expected_value)) == _normalized(str(actual_value))
        if not matches:
            mismatches.append(
                {
                    "field": field,
                    "expected": _decimal_text(expected_value)
                    if field == "label_quantity"
                    else str(expected_value or ""),
                    "actual": _decimal_text(actual_value)
                    if field == "label_quantity"
                    else str(actual_value),
                    "reason": "MISMATCH",
                }
            )
    return mismatches


def _photo_payload(row) -> dict[str, Any]:
    return {
        "photo_id": str(row.photo_id),
        "photo_kind": row.photo_kind,
        "tag_suffix": row.tag_suffix,
        "file_name": row.file_name,
        "content_type": row.content_type,
        "file_size": row.file_size,
        "file_sha256": row.file_sha256,
        # B61: same alias as the receipt photo payload; `purged_at` is stamped
        # when the retention purge clears the bytes (D-39).
        "sha256": row.file_sha256,
        "purged_at": _iso(row.purged_at),
        # D-40: a mistaken upload is marked here; its bytes are kept.
        "voided_at": _iso(row.voided_at),
        "void_reason": row.void_reason,
        "uploaded_by": row.uploaded_by,
        "created_at": _iso(row.created_at),
    }


def save_outbound_task_photo(
    db,
    *,
    task_id: str,
    tag_suffix: str | None,
    file_name: str,
    content_type: str,
    content: bytes,
    uploaded_by: str,
    photo_kind: str = SHIPYARD_PHOTO_PALLET,
    watermark: bool = False,
) -> dict[str, Any]:
    context = _task_context(db, task_id)
    if context is None:
        raise OutboundTaskNotFoundError("出库任务不存在")
    _ensure_task_pending(context)
    if photo_kind not in EXCEPTION_PHOTO_KINDS:
        raise PhotoValidationError(
            "照片类型必须为 PALLET、AREA 或 EXCEPTION",
            {"photo_kind": photo_kind},
        )
    pallet = None
    if tag_suffix:
        if tag_suffix not in set(context.expected_tag_suffixes):
            raise OutboundValidationError(
                "照片后缀不属于当前整票任务",
                {
                    "tag_suffix": tag_suffix,
                    "expected_tag_suffixes": list(context.expected_tag_suffixes),
                },
            )
        pallet = db.execute(
            text(
                """
                SELECT pallet_id, status
                  FROM shipyard_pallet_units
                 WHERE ticket_id = :ticket_id
                   AND tag_suffix = :tag_suffix
                """
            ),
            {
                "ticket_id": str(context.ticket_id),
                "tag_suffix": tag_suffix,
            },
        ).fetchone()
        if pallet is None:
            raise OutboundValidationError(
                "当前票货不存在该托盘后缀",
                {"tag_suffix": tag_suffix},
            )
    if not content:
        raise PhotoValidationError("照片内容为空")
    if len(content) > MAX_UPLOAD_BYTES:
        raise PhotoValidationError("照片超过 10 MiB 大小限制")
    if content_type not in ALLOWED_PHOTO_CONTENT_TYPES:
        raise PhotoValidationError(
            "照片格式必须是 JPEG、PNG 或 WebP",
            {"content_type": content_type},
        )
    # D-35: only the three exception photos are evidence of a released pallet;
    # the ordinary label-recognition photo keeps its original bytes.
    if watermark:
        content = watermark_photo(
            db,
            content=content,
            content_type=content_type,
            warehouse_id=context.warehouse_id,
            actor=uploaded_by,
        )
    row = db.execute(
        text(
            """
            INSERT INTO shipyard_photos
                (ticket_id, warehouse_id, pallet_id, tag_suffix,
                 photo_kind, file_name, content_type, file_size,
                 file_sha256, file_bytes, uploaded_by, outbound_task_id)
            VALUES
                (:ticket_id, :warehouse_id, :pallet_id, :tag_suffix,
                 :photo_kind, :file_name, :content_type, :file_size,
                 :file_sha256, :file_bytes, :uploaded_by, :outbound_task_id)
            RETURNING photo_id, ticket_id, warehouse_id, receipt_id,
                      pallet_id, tag_suffix, photo_kind, file_name,
                      content_type, file_size, file_sha256, uploaded_by,
                      outbound_task_id, outbound_confirmation_id, created_at,
                      purged_at, voided_at, void_reason
            """
        ),
        {
            "ticket_id": str(context.ticket_id),
            "warehouse_id": context.warehouse_id,
            "pallet_id": str(pallet.pallet_id) if pallet else None,
            "tag_suffix": tag_suffix,
            "photo_kind": photo_kind,
            "file_name": file_name[:255],
            "content_type": content_type,
            "file_size": len(content),
            "file_sha256": hashlib.sha256(content).hexdigest(),
            "file_bytes": content,
            "uploaded_by": uploaded_by,
            "outbound_task_id": task_id,
        },
    ).fetchone()
    db.commit()
    return {"photo": _photo_payload(row)}


def _matching_outbound_tasks(db, fields: dict[str, Any], suffix: str | None):
    material_code = fields.get("material_code")
    item_name = fields.get("item_name")
    item_spec = fields.get("item_spec")
    ship_no = fields.get("ship_no")
    production_drawing_no = fields.get("production_drawing_no")
    if not material_code or not item_name:
        return []
    rows = db.execute(
        text(
            """
            SELECT t.task_id, t.task_no, t.outbound_order_id,
                   o.outbound_order_no
              FROM shipyard_outbound_tasks t
              JOIN shipyard_outbound_order_lines l
                ON l.order_line_id = t.order_line_id
              JOIN shipyard_outbound_orders o
                ON o.outbound_order_id = t.outbound_order_id
             WHERE t.status = :pending
               AND upper(trim(l.material_code)) = upper(trim(:material_code))
               AND lower(trim(l.item_name)) = lower(trim(:item_name))
               AND lower(trim(COALESCE(l.item_spec, '')))
                   = lower(trim(COALESCE(:item_spec, '')))
               AND (
                    :ship_no = ''
                    OR upper(trim(l.ship_no)) = upper(trim(:ship_no))
               )
               AND (
                    :production_drawing_no = ''
                    OR upper(trim(l.production_drawing_no))
                        = upper(trim(:production_drawing_no))
               )
               AND (
                    :tag_suffix = ''
                    OR :tag_suffix = ANY(t.expected_tag_suffixes)
               )
             ORDER BY t.created_at
             LIMIT 5
            """
        ),
        {
            "pending": SHIPYARD_OUTBOUND_TASK_PENDING,
            "material_code": material_code,
            "item_name": item_name,
            "item_spec": item_spec or "",
            "ship_no": ship_no or "",
            "production_drawing_no": production_drawing_no or "",
            "tag_suffix": suffix or "",
        },
    ).fetchall()
    return [
        {
            "task_id": str(row.task_id),
            "task_no": row.task_no,
            "outbound_order_id": str(row.outbound_order_id),
            "outbound_order_no": row.outbound_order_no,
        }
        for row in rows
    ]


def recognize_outbound_label_photo(
    db,
    *,
    task_id: str,
    file_name: str,
    content_type: str,
    content: bytes,
    uploaded_by: str,
) -> dict[str, Any]:
    context = _task_context(db, task_id)
    if context is None:
        raise OutboundTaskNotFoundError("出库任务不存在")
    _ensure_task_pending(context)
    photo_result = save_outbound_task_photo(
        db,
        task_id=task_id,
        tag_suffix=None,
        file_name=file_name,
        content_type=content_type,
        content=content,
        uploaded_by=uploaded_by,
    )
    photo = photo_result["photo"]
    try:
        ocr = recognize_label_image(content)
    except (OcrUnavailableError, OcrProviderError) as exc:
        recognition = save_label_recognition(
            db,
            photo_id=photo["photo_id"],
            ticket_id=str(context.ticket_id),
            task_id=task_id,
            warehouse_id=context.warehouse_id,
            result=None,
            status=SHIPYARD_LABEL_RECOGNITION_FAILED,
            actor=uploaded_by,
            error_code=exc.code,
            error_message=exc.message,
        )
        exc.details.update({"photo": photo, "recognition": recognition})
        raise

    fields = dict(ocr.fields)
    suffix = _normalize_suffix(str(fields.get("tag_suffix") or ""))
    scan = fields_scan_view(fields, suffix=suffix or "")
    mismatches = _field_mismatches(context, scan)
    append_required_field_mismatches(
        mismatches,
        scan,
        expected={"item_spec": context.item_spec},
    )
    if suffix and suffix not in set(context.expected_tag_suffixes):
        mismatches.append(
            {
                "field": "tag_suffix",
                "expected": list(context.expected_tag_suffixes),
                "actual": suffix,
                "reason": "MISMATCH",
            }
        )

    pallet = None
    if suffix:
        pallet = db.execute(
            text(
                """
                SELECT pallet_id, status
                  FROM shipyard_pallet_units
                 WHERE ticket_id = :ticket_id
                   AND tag_suffix = :tag_suffix
                """
            ),
            {
                "ticket_id": str(context.ticket_id),
                "tag_suffix": suffix,
            },
        ).fetchone()
        if pallet is None:
            mismatches.append(
                {
                    "field": "tag_suffix",
                    "expected": list(context.expected_tag_suffixes),
                    "actual": suffix,
                    "reason": "NOT_FOUND",
                }
            )
        else:
            db.execute(
                text(
                    """
                    UPDATE shipyard_photos
                       SET tag_suffix = :tag_suffix, pallet_id = :pallet_id
                     WHERE photo_id = :photo_id
                    """
                ),
                {
                    "tag_suffix": suffix,
                    "pallet_id": str(pallet.pallet_id),
                    "photo_id": photo["photo_id"],
                },
            )
            photo["tag_suffix"] = suffix
            photo["pallet_id"] = str(pallet.pallet_id)

    candidates = _matching_outbound_tasks(db, fields, suffix)
    candidates = [
        item for item in candidates if item["task_id"] != str(context.task_id)
    ]
    status = (
        SHIPYARD_LABEL_RECOGNITION_MATCHED
        if suffix and not mismatches
        else SHIPYARD_LABEL_RECOGNITION_NEEDS_REVIEW
    )
    recognition = save_label_recognition(
        db,
        photo_id=photo["photo_id"],
        ticket_id=str(context.ticket_id),
        task_id=task_id,
        warehouse_id=context.warehouse_id,
        result=ocr,
        status=status,
        actor=uploaded_by,
    )
    return {
        "matched": status == SHIPYARD_LABEL_RECOGNITION_MATCHED,
        "needs_suffix": suffix is None,
        "remaining_tag_suffixes": list(context.expected_tag_suffixes),
        "recognized": fields,
        "mismatches": mismatches,
        "candidate_tasks": candidates[:3],
        "photo": photo,
        "recognition": recognition,
        "task": {
            "task_id": str(context.task_id),
            "task_no": context.task_no,
            "planned_quantity": _decimal_text(context.planned_quantity),
            "expected_tag_suffixes": list(context.expected_tag_suffixes),
            "material_code": context.material_code,
            "item_name": context.item_name,
            "item_spec": context.item_spec,
            "location_path_snapshot": context.location_path_snapshot,
        },
    }


def get_outbound_photo(db, *, photo_id: str) -> dict[str, Any]:
    row = db.execute(
        text(
            """
            SELECT photo_id, ticket_id, warehouse_id, pallet_id,
                   outbound_task_id, outbound_confirmation_id,
                   tag_suffix, photo_kind, file_name, content_type,
                   file_size, file_sha256, file_bytes, uploaded_by,
                   created_at, purged_at, voided_at, void_reason
              FROM shipyard_photos
             WHERE photo_id = :photo_id
               -- D-36: a handover photo has no task; its anchor is the order.
               AND (outbound_task_id IS NOT NULL
                    OR outbound_order_id IS NOT NULL)
            """
        ),
        {"photo_id": photo_id},
    ).fetchone()
    if row is None:
        raise PhotoNotFoundError("出库照片不存在")
    return {
        **_photo_payload(row),
        "warehouse_id": row.warehouse_id,
        # NULL for a handover photo: it hangs off the order, not the ticket.
        "ticket_id": str(row.ticket_id) if row.ticket_id else None,
        "file_bytes": bytes(row.file_bytes) if row.file_bytes else None,
    }


def _evidence_photo(
    db,
    photo_id,
    *,
    context,
    suffix: str,
    pallet_id: str,
    actor: str,
):
    row = db.execute(
        text(
            """
            SELECT photo_id, ticket_id, warehouse_id, receipt_id,
                   pallet_id, tag_suffix, photo_kind, file_name,
                   content_type, file_size, file_sha256, uploaded_by,
                   outbound_task_id, outbound_confirmation_id, created_at
              FROM shipyard_photos
             WHERE photo_id = :photo_id
             FOR UPDATE
            """
        ),
        {"photo_id": str(photo_id)},
    ).fetchone()
    if row is None:
        raise PhotoValidationError(
            "吊牌照片不存在",
            {"photo_id": str(photo_id)},
        )
    checks = (
        (str(row.ticket_id) == str(context.ticket_id), "照片不属于当前票货"),
        (
            str(row.outbound_task_id) == str(context.task_id),
            "照片不属于当前出库任务",
        ),
        (row.outbound_confirmation_id is None, "照片已用于其他出库记录"),
        (row.photo_kind == SHIPYARD_PHOTO_PALLET, "照片类型必须为 PALLET"),
        (
            row.tag_suffix is None or row.tag_suffix == suffix,
            "照片后缀与当前托盘不一致",
        ),
        (
            row.pallet_id is None or str(row.pallet_id) == str(pallet_id),
            "照片未关联到正确托盘",
        ),
        (row.uploaded_by == actor, "只能使用当前出库人上传的照片"),
    )
    for passed, message in checks:
        if not passed:
            raise PhotoValidationError(
                message,
                {"photo_id": str(photo_id)},
            )
    return row


def _exception_evidence_photo(
    db,
    photo_id,
    *,
    context,
    suffix: str,
    pallet_id: str,
    actor: str,
    expected_kind: str,
):
    """Load one of the three photos that release an exception pallet (D-31).

    Unlike the normal PALLET evidence, the expected kind is passed in: the
    physical photo must be PALLET, the area photo AREA and the note photo
    EXCEPTION. A missing/foreign/reused photo answers 400 with one code so the
    client can tell "evidence incomplete" apart from the union mismatch.
    """
    row = db.execute(
        text(
            """
            SELECT photo_id, ticket_id, warehouse_id, receipt_id,
                   pallet_id, tag_suffix, photo_kind, file_name,
                   content_type, file_size, file_sha256, uploaded_by,
                   outbound_task_id, outbound_confirmation_id, created_at
              FROM shipyard_photos
             WHERE photo_id = :photo_id
             FOR UPDATE
            """
        ),
        {"photo_id": str(photo_id)},
    ).fetchone()
    if row is None:
        raise OutboundExceptionEvidenceError(
            "异常照片不存在",
            {"photo_id": str(photo_id)},
        )
    checks = (
        (str(row.ticket_id) == str(context.ticket_id), "照片不属于当前票货"),
        (
            str(row.outbound_task_id) == str(context.task_id),
            "照片不属于当前出库任务",
        ),
        (row.outbound_confirmation_id is None, "照片已用于其他出库记录"),
        (
            row.photo_kind == expected_kind,
            f"照片类型必须为 {expected_kind}",
        ),
        (
            row.tag_suffix is None or row.tag_suffix == suffix,
            "照片后缀与当前托盘不一致",
        ),
        (
            row.pallet_id is None or str(row.pallet_id) == str(pallet_id),
            "照片未关联到正确托盘",
        ),
        (row.uploaded_by == actor, "只能使用当前出库人上传的照片"),
    )
    for passed, message in checks:
        if not passed:
            raise OutboundExceptionEvidenceError(
                message,
                {"photo_id": str(photo_id), "expected_kind": expected_kind},
            )
    return row


def _refresh_order_status(db, outbound_order_id: str) -> str:
    task_counts = db.execute(
        text(
            """
            SELECT COUNT(*) AS task_count,
                   COUNT(*) FILTER (WHERE status = 'PENDING')
                       AS pending_count,
                   COUNT(*) FILTER (WHERE status = 'OUTBOUND')
                       AS outbound_count
              FROM shipyard_outbound_tasks
             WHERE outbound_order_id = :outbound_order_id
            """
        ),
        {"outbound_order_id": outbound_order_id},
    ).fetchone()
    shortage_count = db.execute(
        text(
            """
            SELECT COUNT(*)
              FROM shipyard_outbound_order_lines
             WHERE outbound_order_id = :outbound_order_id
               AND allocated_quantity < demand_quantity
            """
        ),
        {"outbound_order_id": outbound_order_id},
    ).scalar()
    if task_counts.pending_count:
        status = (
            SHIPYARD_OUTBOUND_ORDER_PARTIAL
            if task_counts.outbound_count
            else SHIPYARD_OUTBOUND_ORDER_PENDING
        )
    elif shortage_count:
        status = SHIPYARD_OUTBOUND_ORDER_PARTIAL
    else:
        status = SHIPYARD_OUTBOUND_ORDER_OUTBOUND
    db.execute(
        text(
            """
            UPDATE shipyard_outbound_orders
               SET status = :status, updated_at = NOW()
             WHERE outbound_order_id = :outbound_order_id
            """
        ),
        {"status": status, "outbound_order_id": outbound_order_id},
    )
    return status


def _confirmation_summary(db, confirmation_id: str) -> dict[str, Any]:
    confirmation = db.execute(
        text(
            """
            SELECT confirmation_id, task_id, outbound_order_id, ticket_id,
                   idempotency_key, quantity, previous_on_hand,
                   balance_after, bin_id, location_path_snapshot,
                   client_device_id, outbound_by, outbound_at
              FROM shipyard_outbound_confirmations
             WHERE confirmation_id = :confirmation_id
            """
        ),
        {"confirmation_id": confirmation_id},
    ).fetchone()
    pallets = db.execute(
        text(
            """
            SELECT rp.pallet_id, rp.tag_suffix, rp.photo_id,
                   rp.label_recognition_id,
                   lr.status AS label_recognition_status,
                   lr.fields AS label_recognition_fields,
                   ph.file_name, ph.content_type, ph.file_size,
                   ph.file_sha256,
                   (ex.exception_id IS NOT NULL) AS is_exception
              FROM shipyard_outbound_confirmation_pallets rp
              JOIN shipyard_photos ph ON ph.photo_id = rp.photo_id
              LEFT JOIN shipyard_label_recognitions lr
                ON lr.recognition_id = rp.label_recognition_id
              LEFT JOIN shipyard_outbound_exception_pallets ex
                ON ex.confirmation_id = rp.confirmation_id
               AND ex.pallet_id = rp.pallet_id
             WHERE rp.confirmation_id = :confirmation_id
             ORDER BY rp.tag_suffix
            """
        ),
        {"confirmation_id": confirmation_id},
    ).fetchall()
    exceptions = db.execute(
        text(
            """
            SELECT tag_suffix, reason, physical_photo_id,
                   area_photo_id, note_photo_id, created_by, created_at
              FROM shipyard_outbound_exception_pallets
             WHERE confirmation_id = :confirmation_id
             ORDER BY tag_suffix
            """
        ),
        {"confirmation_id": confirmation_id},
    ).fetchall()
    order_payload = get_outbound_order_payload(
        db,
        outbound_order_id=str(confirmation.outbound_order_id),
    )
    task = next(
        (
            item
            for item in order_payload["tasks"]
            if item["task_id"] == str(confirmation.task_id)
        ),
        None,
    )
    return {
        "confirmation": {
            "confirmation_id": str(confirmation.confirmation_id),
            "task_id": str(confirmation.task_id),
            "outbound_order_id": str(confirmation.outbound_order_id),
            "ticket_id": str(confirmation.ticket_id),
            "idempotency_key": confirmation.idempotency_key,
            "quantity": _decimal_text(confirmation.quantity),
            "previous_on_hand": _decimal_text(confirmation.previous_on_hand),
            "balance_after": _decimal_text(confirmation.balance_after),
            "bin_id": confirmation.bin_id,
            "location_path_snapshot": (confirmation.location_path_snapshot),
            "client_device_id": confirmation.client_device_id,
            "outbound_by": confirmation.outbound_by,
            "outbound_at": _iso(confirmation.outbound_at),
        },
        "exception_count": len(exceptions),
        "exceptions": [
            {
                "tag_suffix": row.tag_suffix,
                "reason": row.reason,
                "photo_ids": {
                    "physical": str(row.physical_photo_id),
                    "area": str(row.area_photo_id),
                    "note": str(row.note_photo_id),
                },
                "created_by": row.created_by,
                "created_at": _iso(row.created_at),
            }
            for row in exceptions
        ],
        "pallets": [
            {
                "pallet_id": str(pallet.pallet_id),
                "tag_suffix": pallet.tag_suffix,
                "evidence": (
                    "EXCEPTION" if pallet.is_exception else "LABEL"
                ),
                "label_recognition": {
                    "recognition_id": str(pallet.label_recognition_id),
                    "status": pallet.label_recognition_status,
                    "fields": dict(pallet.label_recognition_fields or {}),
                }
                if pallet.label_recognition_id
                else None,
                "photo": {
                    "photo_id": str(pallet.photo_id),
                    "file_name": pallet.file_name,
                    "content_type": pallet.content_type,
                    "file_size": pallet.file_size,
                    "file_sha256": pallet.file_sha256,
                },
            }
            for pallet in pallets
        ],
        "task": task,
        "order": order_payload["order"],
        "summary": order_payload["summary"],
    }


def confirm_outbound_task(
    db,
    *,
    task_id: str,
    validated,
    outbound_by: str,
    actor_role: str | None = None,
) -> dict[str, Any]:
    # D-31: exception pallets are a manager-only release. Checking before the
    # advisory lock keeps a forbidden call cheap and answers the documented
    # 403 code instead of the generic role_forbidden from the route decorator.
    if validated.exceptions and actor_role not in OUTBOUND_EXCEPTION_ROLES:
        raise OutboundExceptionRoleError(
            "异常出库只能由主管发起",
            {
                "required_roles": list(OUTBOUND_EXCEPTION_ROLES),
                "role": actor_role,
            },
        )
    lock_key = f"{task_id}:outbound:{validated.idempotency_key}"
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": lock_key},
    )
    existing = db.execute(
        text(
            """
            SELECT confirmation_id, idempotency_key
              FROM shipyard_outbound_confirmations
             WHERE task_id = :task_id
            """
        ),
        {"task_id": task_id},
    ).fetchone()
    if existing is not None:
        if existing.idempotency_key != validated.idempotency_key:
            raise OutboundStateError(
                "该票货已经完成出库",
                {
                    "task_id": task_id,
                    "confirmation_id": str(existing.confirmation_id),
                },
            )
        return _confirmation_summary(db, str(existing.confirmation_id))

    context = _task_context(db, task_id, for_update=True)
    if context is None:
        raise OutboundTaskNotFoundError("出库任务不存在")
    _ensure_task_pending(context)
    pallets = _task_pallets(
        db,
        str(context.ticket_id),
        for_update=True,
    )
    expected_suffixes = [pallet.tag_suffix for pallet in pallets]
    if (
        not pallets
        or any(not suffix for suffix in expected_suffixes)
        or len(set(expected_suffixes)) != len(expected_suffixes)
    ):
        raise OutboundValidationError(
            "当前票货的托盘后缀未齐套或存在重复",
            {"tag_suffixes": expected_suffixes},
        )
    if set(expected_suffixes) != set(context.expected_tag_suffixes):
        raise OutboundValidationError(
            "出库任务托盘后缀与库存不一致",
            {
                "task_tag_suffixes": list(context.expected_tag_suffixes),
                "stock_tag_suffixes": expected_suffixes,
            },
        )
    scan_suffixes = [scan.tag_suffix for scan in validated.pallets]
    if len(set(scan_suffixes)) != len(scan_suffixes):
        raise OutboundValidationError(
            "本次提交存在重复托盘后缀",
            {"tag_suffixes": scan_suffixes},
        )
    exception_suffixes = [item.tag_suffix for item in validated.exceptions]
    if len(set(exception_suffixes)) != len(exception_suffixes):
        raise OutboundValidationError(
            "本次提交存在重复异常托盘后缀",
            {"tag_suffixes": exception_suffixes},
        )
    overlapping_suffixes = sorted(set(scan_suffixes) & set(exception_suffixes))
    if overlapping_suffixes:
        raise OutboundValidationError(
            "同一托盘不能同时按正常和异常提交",
            {"tag_suffixes": overlapping_suffixes},
        )
    # D-31: normal pallets and exception pallets together must cover the whole
    # ticket, and neither side may contain the other's pallets.
    submitted_suffixes = scan_suffixes + exception_suffixes
    if set(submitted_suffixes) != set(expected_suffixes):
        raise OutboundValidationError(
            "整票托盘未拍齐",
            {
                "expected_tag_suffixes": expected_suffixes,
                "scanned_tag_suffixes": scan_suffixes,
                "exception_tag_suffixes": exception_suffixes,
                "missing_tag_suffixes": sorted(
                    set(expected_suffixes) - set(submitted_suffixes)
                ),
                "unexpected_tag_suffixes": sorted(
                    set(submitted_suffixes) - set(expected_suffixes)
                ),
            },
        )
    pallet_by_suffix = {pallet.tag_suffix: pallet for pallet in pallets}
    evidence_rows = []
    seen_photo_ids = set()
    seen_pallet_ids = set()
    for scan in validated.pallets:
        pallet = pallet_by_suffix[scan.tag_suffix]
        recognition = load_label_recognition(
            db,
            str(scan.label_recognition_id),
            ticket_id=str(context.ticket_id),
            task_id=str(context.task_id),
            photo_id=str(scan.photo_id),
            for_update=True,
        )
        if recognition.status == SHIPYARD_LABEL_RECOGNITION_FAILED:
            raise OutboundValidationError(
                "吊牌 OCR 识别失败，请重新拍照",
                {"tag_suffix": scan.tag_suffix},
            )
        recognized_suffix = _normalize_suffix(
            str(dict(recognition.fields or {}).get("tag_suffix") or "")
        )
        if recognized_suffix and recognized_suffix != scan.tag_suffix:
            raise OutboundValidationError(
                "OCR 托盘后缀与本次提交不一致",
                {
                    "expected": recognized_suffix,
                    "actual": scan.tag_suffix,
                },
            )
        effective_scan = recognition_scan_view(
            recognition,
            suffix=scan.tag_suffix,
        )
        if pallet.status != SHIPYARD_PALLET_STORED:
            raise OutboundStateError(
                "托盘不是可出库在库状态",
                {
                    "pallet_id": str(pallet.pallet_id),
                    "status": pallet.status,
                },
            )
        if effective_scan.batch_no and _normalized(
            effective_scan.batch_no
        ) != _normalized(pallet.batch_no):
            raise OutboundValidationError(
                "吊牌批次号与库存不一致",
                {"tag_suffix": scan.tag_suffix},
            )
        mismatches = _field_mismatches(context, effective_scan)
        append_required_field_mismatches(
            mismatches,
            effective_scan,
            expected={"item_spec": context.item_spec},
        )
        if mismatches:
            raise OutboundValidationError(
                "吊牌共同信息与出库任务不一致",
                {"tag_suffix": scan.tag_suffix, "mismatches": mismatches},
            )
        photo = _evidence_photo(
            db,
            scan.photo_id,
            context=context,
            suffix=scan.tag_suffix,
            pallet_id=str(pallet.pallet_id),
            actor=outbound_by,
        )
        if photo.photo_id in seen_photo_ids:
            raise PhotoValidationError("同一张照片不能用于多个托盘")
        if pallet.pallet_id in seen_pallet_ids:
            raise OutboundValidationError("同一托盘不能重复核销")
        seen_photo_ids.add(photo.photo_id)
        seen_pallet_ids.add(pallet.pallet_id)
        if photo.tag_suffix is None or photo.pallet_id is None:
            db.execute(
                text(
                    """
                    UPDATE shipyard_photos
                       SET tag_suffix = :tag_suffix,
                           pallet_id = :pallet_id
                     WHERE photo_id = :photo_id
                    """
                ),
                {
                    "tag_suffix": scan.tag_suffix,
                    "pallet_id": str(pallet.pallet_id),
                    "photo_id": str(photo.photo_id),
                },
            )
        evidence_rows.append(
            {
                "scan": effective_scan,
                "pallet": pallet,
                "photo": photo,
                "label_recognition_id": scan.label_recognition_id,
            }
        )

    exception_rows = []
    for item in validated.exceptions:
        pallet = pallet_by_suffix[item.tag_suffix]
        if pallet.status != SHIPYARD_PALLET_STORED:
            raise OutboundStateError(
                "托盘不是可出库在库状态",
                {
                    "pallet_id": str(pallet.pallet_id),
                    "status": pallet.status,
                },
            )
        if pallet.pallet_id in seen_pallet_ids:
            raise OutboundValidationError(
                "同一托盘不能重复核销",
                {"tag_suffix": item.tag_suffix},
            )
        seen_pallet_ids.add(pallet.pallet_id)
        photo_specs = (
            (item.physical_photo_id, SHIPYARD_PHOTO_PALLET, "physical"),
            (item.area_photo_id, SHIPYARD_PHOTO_AREA, "area"),
            (item.note_photo_id, SHIPYARD_PHOTO_EXCEPTION, "note"),
        )
        photo_ids = {}
        for photo_id, expected_kind, key in photo_specs:
            photo = _exception_evidence_photo(
                db,
                photo_id,
                context=context,
                suffix=item.tag_suffix,
                pallet_id=str(pallet.pallet_id),
                actor=outbound_by,
                expected_kind=expected_kind,
            )
            if photo.photo_id in seen_photo_ids:
                raise OutboundExceptionEvidenceError(
                    "同一张照片不能用于多个托盘",
                    {"photo_id": str(photo.photo_id), "tag_suffix": item.tag_suffix},
                )
            seen_photo_ids.add(photo.photo_id)
            photo_ids[key] = photo.photo_id
        exception_rows.append(
            {
                "pallet": pallet,
                "tag_suffix": item.tag_suffix,
                "reason": item.reason,
                "photo_ids": photo_ids,
            }
        )

    quantity = Decimal(context.on_hand_quantity)
    if quantity != Decimal(context.planned_quantity):
        raise OutboundStateError(
            "可用库存与任务分配数量不一致",
            {
                "task_quantity": _decimal_text(context.planned_quantity),
                "on_hand_quantity": _decimal_text(quantity),
            },
        )
    if quantity <= 0:
        raise OutboundStateError("库存数量必须大于零")
    confirmation = db.execute(
        text(
            """
            INSERT INTO shipyard_outbound_confirmations
                (task_id, outbound_order_id, ticket_id, idempotency_key,
                 quantity, previous_on_hand, balance_after, bin_id,
                 location_path_snapshot, scan_payloads,
                 client_device_id, outbound_by)
            VALUES
                (:task_id, :outbound_order_id, :ticket_id,
                 :idempotency_key, :quantity, :previous_on_hand, 0,
                 :bin_id, :location_path_snapshot, :scan_payloads,
                 :client_device_id, :outbound_by)
            RETURNING confirmation_id
            """
        ),
        {
            "task_id": task_id,
            "outbound_order_id": str(context.outbound_order_id),
            "ticket_id": str(context.ticket_id),
            "idempotency_key": validated.idempotency_key,
            "quantity": quantity,
            "previous_on_hand": context.on_hand_quantity,
            "bin_id": context.assigned_bin_id,
            "location_path_snapshot": context.location_path_snapshot,
            "scan_payloads": Json(
                [_scan_payload(item["scan"]) for item in evidence_rows]
            ),
            "client_device_id": validated.client_device_id,
            "outbound_by": outbound_by,
        },
    ).fetchone()
    confirmation_id = confirmation.confirmation_id
    for item in evidence_rows:
        db.execute(
            text(
                """
                INSERT INTO shipyard_outbound_confirmation_pallets
                    (confirmation_id, pallet_id, tag_suffix,
                     photo_id, label_recognition_id)
                VALUES
                    (:confirmation_id, :pallet_id, :tag_suffix,
                     :photo_id, :label_recognition_id)
                """
            ),
            {
                "confirmation_id": confirmation_id,
                "pallet_id": str(item["pallet"].pallet_id),
                "tag_suffix": item["pallet"].tag_suffix,
                "photo_id": str(item["photo"].photo_id),
                "label_recognition_id": item["label_recognition_id"],
            },
        )
        db.execute(
            text(
                """
                UPDATE shipyard_photos
                   SET outbound_confirmation_id = :confirmation_id
                 WHERE photo_id = :photo_id
                """
            ),
            {
                "confirmation_id": confirmation_id,
                "photo_id": str(item["photo"].photo_id),
            },
        )
        db.execute(
            text(
                """
                UPDATE shipyard_pallet_units
                   SET status = :outbound, updated_at = NOW()
                 WHERE pallet_id = :pallet_id
                """
            ),
            {
                "outbound": SHIPYARD_PALLET_OUTBOUND,
                "pallet_id": str(item["pallet"].pallet_id),
            },
        )

    # D-31: exception pallets are recorded on the same confirmation, with the
    # physical photo standing in for the (unreadable) label photo. Their stock
    # movement is the single whole-ticket depletion below, not a per-pallet one.
    for item in exception_rows:
        pallet = item["pallet"]
        db.execute(
            text(
                """
                INSERT INTO shipyard_outbound_confirmation_pallets
                    (confirmation_id, pallet_id, tag_suffix,
                     photo_id, label_recognition_id)
                VALUES
                    (:confirmation_id, :pallet_id, :tag_suffix,
                     :photo_id, NULL)
                """
            ),
            {
                "confirmation_id": confirmation_id,
                "pallet_id": str(pallet.pallet_id),
                "tag_suffix": item["tag_suffix"],
                "photo_id": str(item["photo_ids"]["physical"]),
            },
        )
        for photo_id in item["photo_ids"].values():
            db.execute(
                text(
                    """
                    UPDATE shipyard_photos
                       SET outbound_confirmation_id = :confirmation_id
                     WHERE photo_id = :photo_id
                    """
                ),
                {
                    "confirmation_id": confirmation_id,
                    "photo_id": str(photo_id),
                },
            )
        db.execute(
            text(
                """
                INSERT INTO shipyard_outbound_exception_pallets
                    (confirmation_id, warehouse_id, ticket_id, pallet_id,
                     tag_suffix, reason, physical_photo_id, area_photo_id,
                     note_photo_id, created_by)
                VALUES
                    (:confirmation_id, :warehouse_id, :ticket_id, :pallet_id,
                     :tag_suffix, :reason, :physical_photo_id, :area_photo_id,
                     :note_photo_id, :created_by)
                """
            ),
            {
                "confirmation_id": confirmation_id,
                "warehouse_id": context.warehouse_id,
                "ticket_id": str(context.ticket_id),
                "pallet_id": str(pallet.pallet_id),
                "tag_suffix": item["tag_suffix"],
                "reason": item["reason"],
                "physical_photo_id": str(item["photo_ids"]["physical"]),
                "area_photo_id": str(item["photo_ids"]["area"]),
                "note_photo_id": str(item["photo_ids"]["note"]),
                "created_by": outbound_by,
            },
        )
        db.execute(
            text(
                """
                UPDATE shipyard_pallet_units
                   SET status = :outbound, updated_at = NOW()
                 WHERE pallet_id = :pallet_id
                """
            ),
            {
                "outbound": SHIPYARD_PALLET_OUTBOUND,
                "pallet_id": str(pallet.pallet_id),
            },
        )
        write_audit_log(
            db,
            action_type=ACTION_SHIPYARD_OUTBOUND_EXCEPTION,
            entity_type="shipyard_outbound_task",
            entity_id=0,
            user_id=outbound_by,
            warehouse_id=context.warehouse_id,
            device_id=validated.client_device_id,
            details={
                "task_id": task_id,
                "task_no": context.task_no,
                "outbound_order_id": str(context.outbound_order_id),
                "ticket_id": str(context.ticket_id),
                "ticket_no": context.ticket_no,
                "confirmation_id": str(confirmation_id),
                "tag_suffix": item["tag_suffix"],
                "reason": item["reason"],
                "photo_ids": {
                    key: str(value)
                    for key, value in item["photo_ids"].items()
                },
            },
        )

    db.execute(
        text(
            """
            UPDATE shipyard_cargo_tickets
               SET on_hand_quantity = 0,
                   status = :outbound,
                   updated_at = NOW()
             WHERE ticket_id = :ticket_id
            """
        ),
        {
            "outbound": SHIPYARD_TICKET_OUTBOUND,
            "ticket_id": str(context.ticket_id),
        },
    )
    db.execute(
        text(
            """
            UPDATE shipyard_outbound_tasks
               SET status = :outbound, updated_at = NOW()
             WHERE task_id = :task_id
            """
        ),
        {
            "outbound": SHIPYARD_OUTBOUND_TASK_OUTBOUND,
            "task_id": task_id,
        },
    )
    order_line = db.execute(
        text(
            """
            UPDATE shipyard_outbound_order_lines
               SET fulfilled_quantity = fulfilled_quantity + :quantity,
                   updated_at = NOW()
             WHERE order_line_id = :order_line_id
            RETURNING demand_quantity, allocated_quantity,
                      fulfilled_quantity
            """
        ),
        {
            "quantity": quantity,
            "order_line_id": str(context.order_line_id),
        },
    ).fetchone()
    remaining_tasks = db.execute(
        text(
            """
            SELECT COUNT(*)
              FROM shipyard_outbound_tasks
             WHERE order_line_id = :order_line_id
               AND status = 'PENDING'
            """
        ),
        {"order_line_id": str(context.order_line_id)},
    ).scalar()
    if remaining_tasks:
        line_status = SHIPYARD_OUTBOUND_LINE_ALLOCATED
    elif Decimal(order_line.fulfilled_quantity) >= Decimal(order_line.demand_quantity):
        line_status = SHIPYARD_OUTBOUND_LINE_OUTBOUND
    elif Decimal(order_line.allocated_quantity) < Decimal(order_line.demand_quantity):
        line_status = SHIPYARD_OUTBOUND_LINE_SHORTAGE
    else:
        line_status = SHIPYARD_OUTBOUND_LINE_OUTBOUND
    db.execute(
        text(
            """
            UPDATE shipyard_outbound_order_lines
               SET status = :status, updated_at = NOW()
             WHERE order_line_id = :order_line_id
            """
        ),
        {"status": line_status, "order_line_id": str(context.order_line_id)},
    )
    db.execute(
        text(
            """
            INSERT INTO shipyard_stock_ledger
                (ticket_id, source_type, source_id, quantity_delta,
                 balance_after, warehouse_id, bin_id,
                 location_path_snapshot, actor)
            VALUES
                (:ticket_id, :source_type, :source_id, :quantity_delta,
                 0, :warehouse_id, :bin_id, :location_path_snapshot, :actor)
            """
        ),
        {
            "ticket_id": str(context.ticket_id),
            "source_type": SHIPYARD_LEDGER_OUTBOUND,
            "source_id": confirmation_id,
            "quantity_delta": -quantity,
            "warehouse_id": context.warehouse_id,
            "bin_id": context.assigned_bin_id,
            "location_path_snapshot": context.location_path_snapshot,
            "actor": outbound_by,
        },
    )
    order_status = _refresh_order_status(db, str(context.outbound_order_id))
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_TICKET_OUTBOUND,
        entity_type="shipyard_outbound_task",
        entity_id=0,
        user_id=outbound_by,
        warehouse_id=context.warehouse_id,
        device_id=validated.client_device_id,
        details={
            "task_id": task_id,
            "task_no": context.task_no,
            "outbound_order_id": str(context.outbound_order_id),
            "ticket_id": str(context.ticket_id),
            "confirmation_id": str(confirmation_id),
            "quantity": _decimal_text(quantity),
            "tag_suffixes": sorted(submitted_suffixes),
            "exception_tag_suffixes": sorted(exception_suffixes),
            "location_path_snapshot": context.location_path_snapshot,
            "order_status": order_status,
        },
    )
    db.commit()
    return _confirmation_summary(db, str(confirmation_id))


def confirm_outbound_loading(
    db,
    *,
    outbound_order_id: str,
    validated,
    loaded_by: str,
) -> dict[str, Any]:
    order = db.execute(
        text(
            """
            SELECT outbound_order_id, warehouse_id, outbound_order_no, status
              FROM shipyard_outbound_orders
             WHERE outbound_order_id = :outbound_order_id
             FOR UPDATE
            """
        ),
        {"outbound_order_id": outbound_order_id},
    ).fetchone()
    if order is None:
        raise OutboundOrderNotFoundError("正式出库单不存在")
    existing = db.execute(
        text(
            """
            SELECT loading_confirmation_id, idempotency_key
              FROM shipyard_outbound_loading_confirmations
             WHERE outbound_order_id = :outbound_order_id
               AND voided_at IS NULL
            """
        ),
        {"outbound_order_id": outbound_order_id},
    ).fetchone()
    if existing is not None:
        if existing.idempotency_key != validated.idempotency_key:
            raise OutboundStateError(
                "该出库单已经完成装车确认",
                {"loading_confirmation_id": str(existing.loading_confirmation_id)},
            )
        return get_outbound_order_payload(
            db,
            outbound_order_id=outbound_order_id,
        )
    if order.status != SHIPYARD_OUTBOUND_ORDER_OUTBOUND:
        raise OutboundStateError(
            "只有全部票货完成出库且无缺口的出库单可以确认装车",
            {"status": order.status},
        )
    db.execute(
        text(
            """
            INSERT INTO shipyard_outbound_loading_confirmations
                (outbound_order_id, idempotency_key, notes,
                 client_device_id, loaded_by)
            VALUES
                (:outbound_order_id, :idempotency_key, :notes,
                 :client_device_id, :loaded_by)
            """
        ),
        {
            "outbound_order_id": outbound_order_id,
            "idempotency_key": validated.idempotency_key,
            "notes": validated.notes,
            "client_device_id": validated.client_device_id,
            "loaded_by": loaded_by,
        },
    )
    db.execute(
        text(
            """
            UPDATE shipyard_outbound_orders
               SET status = :status, updated_at = NOW()
             WHERE outbound_order_id = :outbound_order_id
            """
        ),
        {
            "status": SHIPYARD_OUTBOUND_ORDER_LOADED,
            "outbound_order_id": outbound_order_id,
        },
    )
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_OUTBOUND_LOADED,
        entity_type="shipyard_outbound_order",
        entity_id=0,
        user_id=loaded_by,
        warehouse_id=order.warehouse_id,
        device_id=validated.client_device_id,
        details={
            "outbound_order_id": outbound_order_id,
            "outbound_order_no": order.outbound_order_no,
            "notes": validated.notes,
        },
    )
    db.commit()
    return get_outbound_order_payload(
        db,
        outbound_order_id=outbound_order_id,
    )


def unload_outbound_loading(
    db,
    *,
    outbound_order_id: str,
    reason: str,
    unloaded_by: str,
) -> dict[str, Any]:
    """Void the live loading confirmation and put the order back to OUTBOUND.

    D-26 keeps the job to one path: a reason is enough, and nothing else
    changes. Tickets, pallets, stock and the ledger are untouched — whether the
    cargo is really back in the yard is the operator's call, not the system's.
    """
    order = db.execute(
        text(
            """
            SELECT outbound_order_id, warehouse_id, outbound_order_no, status
              FROM shipyard_outbound_orders
             WHERE outbound_order_id = :outbound_order_id
             FOR UPDATE
            """
        ),
        {"outbound_order_id": outbound_order_id},
    ).fetchone()
    if order is None:
        raise OutboundOrderNotFoundError("正式出库单不存在")
    confirmation = db.execute(
        text(
            """
            SELECT loading_confirmation_id, loaded_by, loaded_at
              FROM shipyard_outbound_loading_confirmations
             WHERE outbound_order_id = :outbound_order_id
               AND voided_at IS NULL
             FOR UPDATE
            """
        ),
        {"outbound_order_id": outbound_order_id},
    ).fetchone()
    if order.status != SHIPYARD_OUTBOUND_ORDER_LOADED or confirmation is None:
        raise OutboundOrderNotLoadedError(
            "该出库单没有可撤销的装车确认",
            {"status": order.status},
        )
    voided = db.execute(
        text(
            """
            UPDATE shipyard_outbound_loading_confirmations
               SET voided_at = NOW(), voided_by = :voided_by,
                   void_reason = :void_reason
             WHERE loading_confirmation_id = :loading_confirmation_id
             RETURNING voided_at
            """
        ),
        {
            "voided_by": unloaded_by,
            "void_reason": reason,
            "loading_confirmation_id": str(confirmation.loading_confirmation_id),
        },
    ).fetchone()
    db.execute(
        text(
            """
            UPDATE shipyard_outbound_orders
               SET status = :status, updated_at = NOW()
             WHERE outbound_order_id = :outbound_order_id
            """
        ),
        {
            "status": SHIPYARD_OUTBOUND_ORDER_OUTBOUND,
            "outbound_order_id": outbound_order_id,
        },
    )
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_OUTBOUND_UNLOADED,
        entity_type="shipyard_outbound_order",
        entity_id=0,
        user_id=unloaded_by,
        warehouse_id=order.warehouse_id,
        details={
            "outbound_order_id": outbound_order_id,
            "outbound_order_no": order.outbound_order_no,
            "loading_confirmation_id": str(confirmation.loading_confirmation_id),
            "reason": reason,
            "previous_status": order.status,
            "voided_at": _iso(voided.voided_at),
            "loaded_by": confirmation.loaded_by,
            "loaded_at": _iso(confirmation.loaded_at),
        },
    )
    db.commit()
    payload = get_outbound_order_payload(
        db,
        outbound_order_id=outbound_order_id,
    )
    return {
        "order": payload["order"],
        "unload": {
            "confirmation_id": str(confirmation.loading_confirmation_id),
            "voided_at": _iso(voided.voided_at),
        },
    }
