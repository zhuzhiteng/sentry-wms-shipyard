"""Shipyard receipt exceptions (收货差异单, D-19 / B30).

One exception per inbound manifest, opened by whichever side arrives first: the
acceptance sheet (upload or correction) or the first cargo ticket receipt. Rows
come in two kinds -- ``MATERIAL`` (delivery note x material code x spec, from
the acceptance sheet) and ``TICKET`` (one per cargo ticket, from the receipt) --
and are upserted by their D-19 row key, never accumulated. Closing stores the
resolution and freezes the exception; it never writes stock or touches a ticket.

Both hooks are best-effort: a failure here is logged and rolled back, and must
never fail the receipt or the sheet correction that triggered it.
"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from typing import Any

from sqlalchemy import text

from constants import (
    ACTION_SHIPYARD_RECEIPT_EXCEPTION_CLOSED,
    ACTION_SHIPYARD_RECEIPT_EXCEPTION_CREATED,
    ACTION_SHIPYARD_RECEIPT_EXCEPTION_LINE_UPDATED,
    ACTION_SHIPYARD_RECEIPT_EXCEPTION_UPDATED,
    SHIPYARD_MANIFEST_CONFIRMED,
    SHIPYARD_MANIFEST_PARTIAL,
    SHIPYARD_MANIFEST_VOID,
    SHIPYARD_RECEIPT_EXCEPTION_CLOSED,
    SHIPYARD_RECEIPT_EXCEPTION_OPEN,
)
from services.audit_service import write_audit_log
from services.shipyard.errors import (
    ReceiptExceptionLineNotFoundError,
    ReceiptExceptionLineQuantityError,
    ReceiptExceptionNotFoundError,
    ReceiptExceptionStateError,
    ShipyardValidationError,
)

_LOGGER = logging.getLogger(__name__)

EXCEPTION_STATUSES = (SHIPYARD_RECEIPT_EXCEPTION_OPEN, SHIPYARD_RECEIPT_EXCEPTION_CLOSED)
EXCEPTION_RESOLUTIONS = (
    "REPLENISHED",
    "ACCEPTED",
    "RETURNED",
    "ADJUSTED",
    # D-37: the rejected share went into quarantine instead of leaving/binning.
    "QUARANTINED",
)
LINE_KIND_MATERIAL = "MATERIAL"
LINE_KIND_TICKET = "TICKET"

# Only a confirmed manifest can carry an exception (task book #7): a sheet that
# arrives before the manifest is confirmed waits for the backfill.
_EXCEPTION_MANIFEST_STATUSES = (SHIPYARD_MANIFEST_CONFIRMED, SHIPYARD_MANIFEST_PARTIAL)

_THREE_PLACES = Decimal("0.001")

_QUANTITY_FIELDS = (
    "planned_quantity",
    "accepted_quantity",
    "rejected_quantity",
    "received_quantity",
)
_TEXT_FIELDS = (
    "delivery_note_no",
    "material_code",
    "item_spec",
    "rejected_reason",
    "shortage_status",
)
_UUID_FIELDS = ("inbound_line_id", "ticket_id")
_VALUE_FIELDS = _QUANTITY_FIELDS + _TEXT_FIELDS + _UUID_FIELDS

_EXCEPTION_SELECT = """
    SELECT e.exception_id, e.warehouse_id, e.manifest_id, e.status,
           e.resolution, e.note, e.created_by, e.created_at,
           e.closed_by, e.closed_at, m.manifest_no,
           (SELECT COUNT(*)::int
              FROM shipyard_receipt_exception_lines l
             WHERE l.exception_id = e.exception_id
               AND l.line_kind = 'MATERIAL') AS material_line_count,
           (SELECT COUNT(*)::int
              FROM shipyard_receipt_exception_lines l
             WHERE l.exception_id = e.exception_id
               AND l.line_kind = 'TICKET') AS ticket_line_count,
           (SELECT COUNT(*)::int
              FROM shipyard_receipt_exception_lines l
             WHERE l.exception_id = e.exception_id
               AND l.planned_quantity IS NOT NULL
               AND l.planned_quantity <> COALESCE(
                       CASE WHEN l.line_kind = 'MATERIAL'
                            THEN l.accepted_quantity
                            ELSE l.received_quantity END, 0)) AS variance_count
      FROM shipyard_receipt_exceptions e
      JOIN shipyard_inbound_manifests m ON m.manifest_id = e.manifest_id
"""

_LINE_SELECT = """
    SELECT line_id, line_kind, delivery_note_no, material_code, item_spec,
           planned_quantity, accepted_quantity, rejected_quantity,
           rejected_reason, received_quantity, inbound_line_id, ticket_id,
           shortage_status
      FROM shipyard_receipt_exception_lines
"""


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _decimal_text(value: Any) -> str | None:
    if value is None:
        return None
    return str(Decimal(value).quantize(_THREE_PLACES))


def _quantity(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text_value = str(value).strip()
    return text_value or None


def _material_key(material_code: Any, item_name: Any, item_spec: Any) -> str:
    """Group key for a material, mirroring the acceptance comparison (B20).

    The code wins when present; otherwise name + spec keeps unnamed rows apart.
    Kept local so this module never imports the acceptance service (the
    acceptance route imports this one, and a shared import would cycle).
    """
    code = str(material_code or "").strip().upper()
    if code:
        return code
    return f"{str(item_name or '').strip()}|{str(item_spec or '').strip()}"


def _line_key(
    line_kind: str,
    delivery_note_no: Any,
    material_code: Any,
    item_spec: Any,
    ticket_id: Any,
) -> tuple:
    """D-19 row key, matching ``uq_shipyard_receipt_exception_line_key``."""
    return (
        line_kind,
        _text(delivery_note_no) or "",
        (_text(material_code) or "").upper(),
        _text(item_spec) or "",
        str(ticket_id) if ticket_id else "",
    )


def _advisory_lock(db, key: str) -> None:
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": key},
    )


def _exception_payload(row) -> dict[str, Any]:
    return {
        "exception_id": str(row.exception_id),
        "warehouse_id": int(row.warehouse_id),
        "manifest_id": str(row.manifest_id),
        "manifest_no": row.manifest_no,
        "status": row.status,
        "resolution": row.resolution,
        "note": row.note,
        "material_line_count": int(row.material_line_count),
        "ticket_line_count": int(row.ticket_line_count),
        "variance_count": int(row.variance_count),
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
        "closed_by": row.closed_by,
        "closed_at": _iso(row.closed_at),
    }


def _line_payload(row) -> dict[str, Any]:
    return {
        "line_id": str(row.line_id),
        "line_kind": row.line_kind,
        "delivery_note_no": row.delivery_note_no,
        "material_code": row.material_code,
        "item_spec": row.item_spec,
        "planned_quantity": _decimal_text(row.planned_quantity),
        "accepted_quantity": _decimal_text(row.accepted_quantity),
        "rejected_quantity": _decimal_text(row.rejected_quantity),
        "rejected_reason": row.rejected_reason,
        "received_quantity": _decimal_text(row.received_quantity),
        "inbound_line_id": str(row.inbound_line_id) if row.inbound_line_id else None,
        "ticket_id": str(row.ticket_id) if row.ticket_id else None,
        "shortage_status": row.shortage_status,
    }


def _exception_row(db, *, warehouse_id: int, exception_id: str, for_update: bool):
    lock = "FOR UPDATE OF e" if for_update else ""
    row = db.execute(
        text(
            f"""
            {_EXCEPTION_SELECT}
             WHERE e.exception_id = :exception_id
               AND e.warehouse_id = :warehouse_id
             {lock}
            """  # nosec B608
        ),
        {"exception_id": exception_id, "warehouse_id": warehouse_id},
    ).fetchone()
    if row is None:
        raise ReceiptExceptionNotFoundError("差异单不存在")
    return row


def list_exceptions(
    db,
    *,
    warehouse_id: int,
    status: str | None = None,
    manifest_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    filters = ["e.warehouse_id = :warehouse_id"]
    params: dict[str, Any] = {"warehouse_id": warehouse_id}
    if status is not None:
        filters.append("e.status = :status")
        params["status"] = status
    if manifest_id is not None:
        filters.append("e.manifest_id = :manifest_id")
        params["manifest_id"] = manifest_id
    where = " AND ".join(filters)
    total = db.execute(
        text(
            f"SELECT COUNT(*) FROM shipyard_receipt_exceptions e WHERE {where}"  # nosec B608
        ),
        params,
    ).scalar()
    rows = db.execute(
        text(
            f"""
            {_EXCEPTION_SELECT}
             WHERE {where}
             ORDER BY e.created_at DESC, e.exception_id DESC
             LIMIT :limit OFFSET :offset
            """  # nosec B608
        ),
        {**params, "limit": limit, "offset": offset},
    ).fetchall()
    return {"items": [_exception_payload(row) for row in rows], "total": int(total)}


def get_exception(
    db,
    *,
    warehouse_id: int,
    exception_id: str,
) -> dict[str, Any]:
    row = _exception_row(
        db,
        warehouse_id=warehouse_id,
        exception_id=exception_id,
        for_update=False,
    )
    return _detail_payload(db, row)


def _detail_payload(db, row) -> dict[str, Any]:
    lines = db.execute(
        text(f"{_LINE_SELECT} WHERE exception_id = :exception_id ORDER BY line_kind, line_id"),  # nosec B608
        {"exception_id": str(row.exception_id)},
    ).fetchall()
    payloads = [_line_payload(line) for line in lines]
    material_lines = [line for line in payloads if line["line_kind"] == LINE_KIND_MATERIAL]
    ticket_lines = [line for line in payloads if line["line_kind"] == LINE_KIND_TICKET]

    # D-19: the planned quantity is authoritative from the inbound manifest, so
    # the total does not depend on which side has reported yet.
    planned = db.execute(
        text(
            """
            SELECT COALESCE(SUM(declared_quantity), 0)
              FROM shipyard_inbound_lines
             WHERE manifest_id = :manifest_id
            """
        ),
        {"manifest_id": str(row.manifest_id)},
    ).scalar()
    sums = db.execute(
        text(
            """
            SELECT
                COALESCE(SUM(accepted_quantity) FILTER (
                    WHERE line_kind = 'MATERIAL'), 0) AS accepted,
                COALESCE(SUM(rejected_quantity) FILTER (
                    WHERE line_kind = 'MATERIAL'), 0) AS rejected,
                COALESCE(SUM(received_quantity) FILTER (
                    WHERE line_kind = 'TICKET'), 0) AS received
              FROM shipyard_receipt_exception_lines
             WHERE exception_id = :exception_id
            """
        ),
        {"exception_id": str(row.exception_id)},
    ).fetchone()
    planned_quantity = _quantity(planned) or Decimal("0")
    received_quantity = _quantity(sums.received) or Decimal("0")
    return {
        "exception": _exception_payload(row),
        "material_lines": material_lines,
        "ticket_lines": ticket_lines,
        "totals": {
            "planned": _decimal_text(planned_quantity),
            "accepted": _decimal_text(_quantity(sums.accepted) or Decimal("0")),
            "rejected": _decimal_text(_quantity(sums.rejected) or Decimal("0")),
            "received": _decimal_text(received_quantity),
            # Negative means over-delivery (超交).
            "short_delivery": _decimal_text(planned_quantity - received_quantity),
        },
    }


def _manifest_by_delivery_note(
    db,
    *,
    warehouse_id: int,
    delivery_note_no: str,
) -> str | None:
    """Resolve the manifest of a delivery note, mirroring the sheet matcher.

    Returns ``None`` when the note is empty, matches nothing or matches more
    than one manifest: an ambiguous note must not create an exception.
    """
    note = (delivery_note_no or "").strip()
    if not note:
        return None
    rows = db.execute(
        text(
            """
            SELECT DISTINCT m.manifest_id
              FROM shipyard_inbound_manifests m
              JOIN shipyard_inbound_lines l
                ON l.manifest_id = m.manifest_id
             WHERE m.warehouse_id = :warehouse_id
               AND m.status <> 'VOID'
               AND btrim(l.delivery_note_no) = :delivery_note_no
            """
        ),
        {"warehouse_id": warehouse_id, "delivery_note_no": note},
    ).fetchall()
    if len(rows) != 1:
        return None
    return str(rows[0].manifest_id)


def _ensure_exception(
    db,
    *,
    warehouse_id: int,
    manifest_id: str,
    manifest_no: str,
    actor: str,
) -> dict[str, Any]:
    row = db.execute(
        text(
            """
            SELECT exception_id, status
              FROM shipyard_receipt_exceptions
             WHERE manifest_id = :manifest_id
            """
        ),
        {"manifest_id": manifest_id},
    ).fetchone()
    if row is not None:
        return {
            "exception_id": str(row.exception_id),
            "status": row.status,
            "created": False,
        }
    inserted = db.execute(
        text(
            """
            INSERT INTO shipyard_receipt_exceptions
                (warehouse_id, manifest_id, status, created_by)
            VALUES
                (:warehouse_id, :manifest_id, 'OPEN', :created_by)
            RETURNING exception_id
            """
        ),
        {
            "warehouse_id": warehouse_id,
            "manifest_id": manifest_id,
            "created_by": actor,
        },
    ).fetchone()
    exception_id = str(inserted.exception_id)
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_RECEIPT_EXCEPTION_CREATED,
        entity_type="shipyard_receipt_exception",
        entity_id=0,
        user_id=actor,
        warehouse_id=warehouse_id,
        details={
            "exception_id": exception_id,
            "manifest_id": manifest_id,
            "manifest_no": manifest_no,
        },
    )
    return {
        "exception_id": exception_id,
        "status": SHIPYARD_RECEIPT_EXCEPTION_OPEN,
        "created": True,
    }


def _existing_lines(db, exception_id: str) -> dict[tuple, Any]:
    rows = db.execute(
        text(f"{_LINE_SELECT} WHERE exception_id = :exception_id"),  # nosec B608
        {"exception_id": exception_id},
    ).fetchall()
    return {
        _line_key(
            row.line_kind,
            row.delivery_note_no,
            row.material_code,
            row.item_spec,
            row.ticket_id,
        ): row
        for row in rows
    }


def _same_value(field: str, current: Any, wanted: Any) -> bool:
    if field in _QUANTITY_FIELDS:
        return _quantity(current) == _quantity(wanted)
    if field in _UUID_FIELDS:
        return (str(current) if current else None) == (str(wanted) if wanted else None)
    return _text(current) == _text(wanted)


def _upsert_line(
    db,
    *,
    exception_id: str,
    line_kind: str,
    key: tuple,
    values: dict[str, Any],
    existing: dict[tuple, Any],
) -> int:
    """Insert or overwrite one row; returns 1 when the sheet changed."""
    current = existing.get(key)
    if current is None:
        inserted = db.execute(
            text(
                """
                INSERT INTO shipyard_receipt_exception_lines
                    (exception_id, line_kind, delivery_note_no, material_code,
                     item_spec, planned_quantity, accepted_quantity,
                     rejected_quantity, rejected_reason, received_quantity,
                     inbound_line_id, ticket_id, shortage_status,
                     manufacturer_name, ship_no)
                VALUES
                    (:exception_id, :line_kind, :delivery_note_no,
                     :material_code, :item_spec, :planned_quantity,
                     :accepted_quantity, :rejected_quantity, :rejected_reason,
                     :received_quantity, CAST(:inbound_line_id AS uuid),
                     CAST(:ticket_id AS uuid), :shortage_status,
                     :manufacturer_name, :ship_no)
                RETURNING line_id
                """
            ),
            {
                "exception_id": exception_id,
                "line_kind": line_kind,
                **values,
            },
        ).fetchone()
        # Remember the row: a sheet may repeat the same row key, and the second
        # occurrence must overwrite this one instead of colliding on the key.
        existing[key] = SimpleNamespace(line_id=inserted.line_id, **values)
        return 1
    if all(
        _same_value(field, getattr(current, field), values[field])
        for field in _VALUE_FIELDS
    ):
        return 0
    db.execute(
        text(
            """
            UPDATE shipyard_receipt_exception_lines
               SET delivery_note_no = :delivery_note_no,
                   material_code = :material_code,
                   item_spec = :item_spec,
                   planned_quantity = :planned_quantity,
                   accepted_quantity = :accepted_quantity,
                   rejected_quantity = :rejected_quantity,
                   rejected_reason = :rejected_reason,
                   received_quantity = :received_quantity,
                   inbound_line_id = CAST(:inbound_line_id AS uuid),
                   ticket_id = CAST(:ticket_id AS uuid),
                   shortage_status = :shortage_status
             WHERE line_id = :line_id
            """
        ),
        {
            "line_id": str(current.line_id),
            **values,
        },
    )
    return 1


def _manifest_plan(db, manifest_id: str) -> dict[str, Decimal]:
    """Declared quantity per material key of a manifest (D-19 planned source)."""
    rows = db.execute(
        text(
            """
            SELECT material_code, item_name, item_spec, declared_quantity
              FROM shipyard_inbound_lines
             WHERE manifest_id = :manifest_id
            """
        ),
        {"manifest_id": manifest_id},
    ).fetchall()
    plan: dict[str, Decimal] = {}
    for row in rows:
        key = _material_key(row.material_code, row.item_name, row.item_spec)
        plan[key] = plan.get(key, Decimal("0")) + (
            _quantity(row.declared_quantity) or Decimal("0")
        )
    return plan


def _manifest_manufacturers(db, manifest_id: str) -> dict[str, str | None]:
    """Unique manufacturer per material code inside one manifest (B34 / D-22).

    A material code can legitimately appear under more than one manufacturer in
    the same manifest; those stay unattributed (``None``) rather than guessing.
    """
    rows = db.execute(
        text(
            """
            SELECT material_code, manufacturer_name
              FROM shipyard_inbound_lines
             WHERE manifest_id = :manifest_id
               AND material_code IS NOT NULL
            """
        ),
        {"manifest_id": manifest_id},
    ).fetchall()
    seen: dict[str, set[str]] = {}
    for row in rows:
        code = _text(row.material_code)
        if code is None:
            continue
        seen.setdefault(code, set()).add(_text(row.manufacturer_name) or "")
    return {
        code: (next(iter(names)) or None) if len(names) == 1 else None
        for code, names in seen.items()
    }


def _manifest_state(db, manifest_id: str):
    return db.execute(
        text(
            """
            SELECT manifest_id, manifest_no, warehouse_id, status
              FROM shipyard_inbound_manifests
             WHERE manifest_id = :manifest_id
            """
        ),
        {"manifest_id": manifest_id},
    ).fetchone()


def _audit_updated(
    db,
    *,
    exception_id: str,
    manifest_id: str,
    warehouse_id: int,
    actor: str,
    source: str,
) -> None:
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_RECEIPT_EXCEPTION_UPDATED,
        entity_type="shipyard_receipt_exception",
        entity_id=0,
        user_id=actor,
        warehouse_id=warehouse_id,
        details={
            "exception_id": exception_id,
            "manifest_id": manifest_id,
            "source": source,
        },
    )


def _material_line_values(
    item: dict[str, Any],
    *,
    plan: dict[str, Decimal],
    delivery_note_no: str | None,
    manufacturers: dict[str, str | None],
) -> dict[str, Any]:
    # D-19 keeps the quality verdict on the material row: accepted is the
    # qualified quantity, falling back to the supplied quantity when the sheet
    # only records one number (same fallback as the B20 comparison).
    accepted = item.get("qualified_quantity")
    if accepted is None:
        accepted = item.get("supplied_quantity")
    material_code = _text(item.get("material_code"))
    return {
        "delivery_note_no": delivery_note_no,
        "material_code": material_code,
        "item_spec": _text(item.get("item_spec")),
        "planned_quantity": plan.get(
            _material_key(
                item.get("material_code"),
                item.get("item_name"),
                item.get("item_spec"),
            )
        ),
        "accepted_quantity": _quantity(accepted),
        "rejected_quantity": _quantity(item.get("unqualified_quantity")),
        "rejected_reason": _text(item.get("unqualified_reason")),
        "received_quantity": None,
        "inbound_line_id": None,
        "ticket_id": None,
        "shortage_status": None,
        # B34: a material row only carries the manufacturer when the manifest
        # has exactly one for that material code; it has no single ship.
        "manufacturer_name": (
            manufacturers.get(material_code) if material_code else None
        ),
        "ship_no": None,
    }


def record_acceptance_exception(db, *, sheet_id: str, actor: str) -> dict[str, Any] | None:
    """Upsert the MATERIAL rows of one acceptance sheet into its exception.

    Returns ``None`` (and logs a warning) when the sheet has no confirmed
    manifest, so the backfill can pick it up later.
    """
    sheet = db.execute(
        text(
            """
            SELECT sheet_id, warehouse_id, manifest_id, delivery_note_no, parsed
              FROM shipyard_acceptance_sheets
             WHERE sheet_id = :sheet_id
            """
        ),
        {"sheet_id": sheet_id},
    ).fetchone()
    if sheet is None:
        return None
    parsed = sheet.parsed or {}
    fields = parsed.get("fields") or {}
    delivery_note_no = _text(fields.get("delivery_note_no")) or _text(
        sheet.delivery_note_no
    )
    manifest_id = str(sheet.manifest_id) if sheet.manifest_id else None
    if manifest_id is None:
        manifest_id = _manifest_by_delivery_note(
            db,
            warehouse_id=int(sheet.warehouse_id),
            delivery_note_no=delivery_note_no or "",
        )
    if manifest_id is None:
        _LOGGER.warning(
            "acceptance sheet %s is not linked to an inbound manifest; "
            "receipt exception skipped",
            sheet_id,
        )
        return None

    manifest = _manifest_state(db, manifest_id)
    if manifest is None:
        return None
    warehouse_id = int(manifest.warehouse_id)
    if warehouse_id != int(sheet.warehouse_id):
        _LOGGER.warning(
            "acceptance sheet %s belongs to warehouse %s but manifest %s to %s; "
            "receipt exception skipped",
            sheet_id,
            sheet.warehouse_id,
            manifest_id,
            warehouse_id,
        )
        return None
    if manifest.status not in _EXCEPTION_MANIFEST_STATUSES:
        _LOGGER.warning(
            "manifest %s is %s, receipt exception deferred to backfill",
            manifest_id,
            manifest.status,
        )
        return None

    _advisory_lock(db, f"receipt-exception:{manifest_id}")
    target = _ensure_exception(
        db,
        warehouse_id=warehouse_id,
        manifest_id=manifest_id,
        manifest_no=manifest.manifest_no,
        actor=actor,
    )
    if target["status"] == SHIPYARD_RECEIPT_EXCEPTION_CLOSED:
        return None

    plan = _manifest_plan(db, manifest_id)
    manufacturers = _manifest_manufacturers(db, manifest_id)
    existing = _existing_lines(db, target["exception_id"])
    changed = 0
    for item in parsed.get("items") or []:
        if not isinstance(item, dict):
            continue
        values = _material_line_values(
            item,
            plan=plan,
            delivery_note_no=delivery_note_no,
            manufacturers=manufacturers,
        )
        key = _line_key(
            LINE_KIND_MATERIAL,
            values["delivery_note_no"],
            values["material_code"],
            values["item_spec"],
            None,
        )
        changed += _upsert_line(
            db,
            exception_id=target["exception_id"],
            line_kind=LINE_KIND_MATERIAL,
            key=key,
            values=values,
            existing=existing,
        )
    if changed and not target["created"]:
        _audit_updated(
            db,
            exception_id=target["exception_id"],
            manifest_id=manifest_id,
            warehouse_id=warehouse_id,
            actor=actor,
            source="acceptance_sheet",
        )
    return {
        "exception_id": target["exception_id"],
        "created": target["created"],
        "material_lines_changed": changed,
    }


def record_ticket_receipt_exception(
    db, *, ticket_id: str, actor: str
) -> dict[str, Any] | None:
    """Upsert the TICKET row of one cargo ticket into its manifest exception."""
    row = db.execute(
        text(
            """
            SELECT t.ticket_id, t.received_quantity, t.shortage_status,
                   l.line_id, l.delivery_note_no, l.material_code, l.item_spec,
                   l.declared_quantity, l.ship_no, l.manufacturer_name,
                   m.manifest_id, m.manifest_no, m.warehouse_id,
                   m.status AS manifest_status
              FROM shipyard_cargo_tickets t
              JOIN shipyard_inbound_lines l ON l.line_id = t.inbound_line_id
              JOIN shipyard_inbound_manifests m ON m.manifest_id = l.manifest_id
             WHERE t.ticket_id = :ticket_id
            """
        ),
        {"ticket_id": ticket_id},
    ).fetchone()
    if row is None or row.manifest_status == SHIPYARD_MANIFEST_VOID:
        return None
    manifest_id = str(row.manifest_id)
    warehouse_id = int(row.warehouse_id)

    _advisory_lock(db, f"receipt-exception:{manifest_id}")
    target = _ensure_exception(
        db,
        warehouse_id=warehouse_id,
        manifest_id=manifest_id,
        manifest_no=row.manifest_no,
        actor=actor,
    )
    if target["status"] == SHIPYARD_RECEIPT_EXCEPTION_CLOSED:
        return None

    # The row carries the ticket's cumulative received quantity: one row per
    # ticket, so a second arrival for the same ticket must not shrink it.
    values = {
        "delivery_note_no": _text(row.delivery_note_no),
        "material_code": _text(row.material_code),
        "item_spec": _text(row.item_spec),
        "planned_quantity": _quantity(row.declared_quantity),
        "accepted_quantity": None,
        "rejected_quantity": None,
        "rejected_reason": None,
        "received_quantity": _quantity(row.received_quantity),
        "inbound_line_id": str(row.line_id),
        "ticket_id": str(row.ticket_id),
        "shortage_status": row.shortage_status,
        # B34: the ticket row inherits its ship and manufacturer from the
        # manifest line it was split from.
        "manufacturer_name": _text(row.manufacturer_name),
        "ship_no": _text(row.ship_no),
    }
    key = _line_key(
        LINE_KIND_TICKET,
        values["delivery_note_no"],
        values["material_code"],
        values["item_spec"],
        values["ticket_id"],
    )
    changed = _upsert_line(
        db,
        exception_id=target["exception_id"],
        line_kind=LINE_KIND_TICKET,
        key=key,
        values=values,
        existing=_existing_lines(db, target["exception_id"]),
    )
    if changed and not target["created"]:
        _audit_updated(
            db,
            exception_id=target["exception_id"],
            manifest_id=manifest_id,
            warehouse_id=warehouse_id,
            actor=actor,
            source="ticket_receipt",
        )
    return {
        "exception_id": target["exception_id"],
        "created": target["created"],
        "material_lines_changed": changed,
    }


def try_record_acceptance_exception(db, *, sheet_id: str, actor: str) -> None:
    """Best-effort hook: never let the exception break the sheet correction."""
    try:
        record_acceptance_exception(db, sheet_id=sheet_id, actor=actor)
        db.commit()
    except Exception:
        db.rollback()
        _LOGGER.warning(
            "receipt exception hook failed for acceptance sheet %s",
            sheet_id,
            exc_info=True,
        )


def try_record_ticket_receipt_exception(db, *, ticket_id: str, actor: str) -> None:
    """Best-effort hook: never let the exception break a confirmed receipt."""
    try:
        record_ticket_receipt_exception(db, ticket_id=ticket_id, actor=actor)
        db.commit()
    except Exception:
        db.rollback()
        _LOGGER.warning(
            "receipt exception hook failed for ticket %s",
            ticket_id,
            exc_info=True,
        )


def close_exception(
    db,
    *,
    warehouse_id: int,
    exception_id: str,
    resolution: str,
    note: str | None,
    closed_by: str,
) -> dict[str, Any]:
    """Close an OPEN exception with the chosen resolution; never writes stock."""
    row = _exception_row(
        db,
        warehouse_id=warehouse_id,
        exception_id=exception_id,
        for_update=True,
    )
    if row.status != SHIPYARD_RECEIPT_EXCEPTION_OPEN:
        raise ReceiptExceptionStateError(
            "差异单已关闭",
            {"exception_id": str(row.exception_id), "status": row.status},
        )
    db.execute(
        text(
            """
            UPDATE shipyard_receipt_exceptions
               SET status = :status,
                   resolution = :resolution,
                   note = COALESCE(:note, note),
                   closed_by = :closed_by,
                   closed_at = NOW()
             WHERE exception_id = :exception_id
            """
        ),
        {
            "status": SHIPYARD_RECEIPT_EXCEPTION_CLOSED,
            "resolution": resolution,
            "note": note,
            "closed_by": closed_by,
            "exception_id": exception_id,
        },
    )
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_RECEIPT_EXCEPTION_CLOSED,
        entity_type="shipyard_receipt_exception",
        entity_id=0,
        user_id=closed_by,
        warehouse_id=warehouse_id,
        details={
            "exception_id": exception_id,
            "manifest_id": str(row.manifest_id),
            "manifest_no": row.manifest_no,
            "resolution": resolution,
            "note": note,
        },
    )
    db.commit()
    return get_exception(db, warehouse_id=warehouse_id, exception_id=exception_id)


def update_exception_line(
    db,
    *,
    warehouse_id: int,
    exception_id: str,
    line_id: str,
    accepted_quantity: Decimal | None = None,
    rejected_quantity: Decimal | None = None,
    rejected_reason: str | None = None,
    actor: str,
) -> dict[str, Any]:
    """Manually record the quality verdict on one exception line (D-37, B66).

    Only an open exception may be edited. The numbers are *bookkeeping*: this
    endpoint writes no ticket, no stock and no ledger row. Splitting the
    rejected share into quarantine is the separate quarantine endpoint -- record
    first, then split.

    ``accepted + rejected <= planned`` is checked when the line has a planned
    quantity (a MATERIAL line whose material never matched the manifest has
    none); a missing field keeps its stored value, so a client can patch just
    the rejected count.
    """

    exception = _exception_row(
        db,
        warehouse_id=warehouse_id,
        exception_id=exception_id,
        for_update=True,
    )
    if exception.status != SHIPYARD_RECEIPT_EXCEPTION_OPEN:
        raise ReceiptExceptionStateError(
            "差异单已关闭，不能再改数量",
            {
                "exception_id": str(exception.exception_id),
                "status": exception.status,
            },
        )

    line = db.execute(
        text(
            """
            SELECT line_id, line_kind, planned_quantity, accepted_quantity,
                   rejected_quantity, rejected_reason, ticket_id
              FROM shipyard_receipt_exception_lines
             WHERE line_id = :line_id
               AND exception_id = :exception_id
             FOR UPDATE
            """
        ),
        {"line_id": line_id, "exception_id": exception_id},
    ).fetchone()
    if line is None:
        raise ReceiptExceptionLineNotFoundError(
            "差异单行不存在", {"line_id": line_id, "exception_id": exception_id}
        )

    if accepted_quantity is None and rejected_quantity is None and rejected_reason is None:
        raise ShipyardValidationError(
            "至少提供一个要修改的字段",
            {"line_id": line_id, "fields": ["accepted_quantity", "rejected_quantity", "rejected_reason"]},
        )

    old = {
        "accepted_quantity": _decimal_text(line.accepted_quantity),
        "rejected_quantity": _decimal_text(line.rejected_quantity),
        "rejected_reason": line.rejected_reason,
    }
    new_accepted = (
        Decimal(accepted_quantity)
        if accepted_quantity is not None
        else _quantity(line.accepted_quantity)
    )
    new_rejected = (
        Decimal(rejected_quantity)
        if rejected_quantity is not None
        else _quantity(line.rejected_quantity)
    )
    new_reason = (
        rejected_reason if rejected_reason is not None else line.rejected_reason
    )

    planned = _quantity(line.planned_quantity)
    if planned is not None:
        total = (new_accepted or Decimal("0")) + (new_rejected or Decimal("0"))
        if total > planned:
            raise ReceiptExceptionLineQuantityError(
                "合格数量与不合格数量之和不能超过计划数量",
                {
                    "line_id": line_id,
                    "planned_quantity": _decimal_text(planned),
                    "accepted_quantity": _decimal_text(new_accepted),
                    "rejected_quantity": _decimal_text(new_rejected),
                    "sum": _decimal_text(total),
                },
            )

    db.execute(
        text(
            """
            UPDATE shipyard_receipt_exception_lines
               SET accepted_quantity = :accepted_quantity,
                   rejected_quantity = :rejected_quantity,
                   rejected_reason = :rejected_reason
             WHERE line_id = :line_id
            """
        ),
        {
            "accepted_quantity": new_accepted,
            "rejected_quantity": new_rejected,
            "rejected_reason": new_reason,
            "line_id": line_id,
        },
    )
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_RECEIPT_EXCEPTION_LINE_UPDATED,
        entity_type="shipyard_receipt_exception_line",
        entity_id=0,
        user_id=actor,
        warehouse_id=warehouse_id,
        details={
            "exception_id": exception_id,
            "manifest_id": str(exception.manifest_id),
            "manifest_no": exception.manifest_no,
            "line_id": line_id,
            "line_kind": line.line_kind,
            "ticket_id": str(line.ticket_id) if line.ticket_id else None,
            "old": old,
            "new": {
                "accepted_quantity": _decimal_text(new_accepted),
                "rejected_quantity": _decimal_text(new_rejected),
                "rejected_reason": new_reason,
            },
        },
    )
    db.commit()

    updated = db.execute(
        text(f"{_LINE_SELECT} WHERE line_id = :line_id"),  # nosec B608
        {"line_id": line_id},
    ).fetchone()
    return {
        "exception_id": exception_id,
        "status": exception.status,
        "line": _line_payload(updated),
    }


def backfill(db, *, warehouse_id: int, actor: str) -> dict[str, int]:
    """One-off fill of the exceptions missed while a manifest was not confirmed.

    Only missing headers are created; existing ones are refreshed by the same
    upserts. Every candidate commits on its own so one bad row cannot block the
    rest of the warehouse.
    """
    candidates: list[tuple[str, str]] = []
    sheets = db.execute(
        text(
            """
            SELECT s.sheet_id
              FROM shipyard_acceptance_sheets s
              JOIN shipyard_inbound_manifests m ON m.manifest_id = s.manifest_id
             WHERE s.warehouse_id = :warehouse_id
               AND m.status <> 'VOID'
             ORDER BY s.created_at
            """
        ),
        {"warehouse_id": warehouse_id},
    ).fetchall()
    candidates.extend(("sheet", str(row.sheet_id)) for row in sheets)
    tickets = db.execute(
        text(
            """
            SELECT t.ticket_id
              FROM shipyard_cargo_tickets t
              JOIN shipyard_inbound_lines l ON l.line_id = t.inbound_line_id
              JOIN shipyard_inbound_manifests m ON m.manifest_id = l.manifest_id
             WHERE m.warehouse_id = :warehouse_id
               AND m.status <> 'VOID'
               AND t.received_quantity > 0
             ORDER BY t.created_at
            """
        ),
        {"warehouse_id": warehouse_id},
    ).fetchall()
    candidates.extend(("ticket", str(row.ticket_id)) for row in tickets)

    created = 0
    for kind, identifier in candidates:
        try:
            if kind == "sheet":
                result = record_acceptance_exception(
                    db, sheet_id=identifier, actor=actor
                )
            else:
                result = record_ticket_receipt_exception(
                    db, ticket_id=identifier, actor=actor
                )
            db.commit()
        except Exception:
            db.rollback()
            _LOGGER.warning(
                "receipt exception backfill failed for %s %s",
                kind,
                identifier,
                exc_info=True,
            )
            continue
        if result is not None and result["created"]:
            created += 1
    return {"created": created, "scanned": len(candidates)}
