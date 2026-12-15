"""Rejected-quantity quarantine (不合格隔离待检, B66 / D-37, D-38).

Two moves, one policy:

* ``create_quarantine`` splits the rejected share off a received ticket. Stock is
  ticket-level (one ticket = material + lot + area + quantity), so a partial
  rejection has to become its own ticket: the good share stays put and stays
  allocatable, the bad share gets ``QUARANTINED`` and a bin in a ``QUARANTINE``
  zone. The split copies the D-25 rules -- new ``part_index`` under the same
  per-line advisory lock, ``split_from_ticket_id``, ``SUM(declared)`` conserved,
  source may not be emptied -- but it moves *quantity*, not pallets: the
  quarantine decision is made on the received count, there is no pallet suffix
  to move, and the source keeps its own pallet labels. The new ticket does get
  **one** synthetic pallet (``1-1``, ``STORED``), because the bad share is one
  physical pallet for the outbound scan path; the REJECT exit marks it
  ``OUTBOUND`` when it leaves the warehouse.
* ``release_quarantine`` is the second half: quality control either passes the
  ticket back into normal stock (``IN_STOCK`` + a normal-area bin) or rejects it
  back to the factory (``CANCELLED``, on-hand zero, one negative ``ADJUSTMENT``
  ledger row).

No stock ledger row is written by the split itself (D-25): the receipt already
booked the stock, the split only changes which ticket owns it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from constants import (
    ACTION_SHIPYARD_TICKET_QUARANTINE_RESOLVED,
    ACTION_SHIPYARD_TICKET_QUARANTINED,
    SHIPYARD_LEDGER_ADJUSTMENT,
    SHIPYARD_MANIFEST_VOID,
    SHIPYARD_PALLET_OUTBOUND,
    SHIPYARD_PALLET_STORED,
    SHIPYARD_SHORTAGE_NONE,
    SHIPYARD_TICKET_CANCELLED,
    SHIPYARD_TICKET_IN_STOCK,
    SHIPYARD_TICKET_PARTIAL,
    SHIPYARD_TICKET_QUARANTINED,
)
from services.audit_service import write_audit_log
from services.shipyard.errors import (
    QuarantineQuantityError,
    QuarantineReleaseBinError,
    QuarantineReleaseBinNotFoundError,
    QuarantineStateError,
    QuarantineWouldEmptyTicketError,
    QuarantineZoneMissingError,
    TicketNotFoundError,
    TicketStateError,
)

QUARANTINE_ZONE_TYPE = "QUARANTINE"
QUARANTINE_SOURCE_STATUSES = (SHIPYARD_TICKET_IN_STOCK, SHIPYARD_TICKET_PARTIAL)
PASS_DECISION = "PASS"
REJECT_DECISION = "REJECT"
QUARANTINE_DECISIONS = (PASS_DECISION, REJECT_DECISION)
# The quarantined share is one physical pallet of its own; its tag starts at
# the first slot so the outbound scan format (``1-1``) is already valid.
QUARANTINE_PALLET_SUFFIX = "1-1"

_QUANTUM = Decimal("0.001")

_TICKET_SELECT = """
SELECT t.ticket_id, t.ticket_no, t.inbound_line_id, t.item_id,
       t.declared_quantity, t.received_quantity, t.on_hand_quantity,
       t.expected_pallet_count, t.assigned_bin_id, t.location_path_snapshot,
       t.stock_lot_number, t.status, t.shortage_status, t.part_index,
       t.split_from_ticket_id, t.quarantined_at, t.quarantine_reason,
       t.created_at,
       m.manifest_id, m.manifest_no, m.warehouse_id,
       b.bin_code, z.zone_code, z.zone_name, z.zone_type
  FROM shipyard_cargo_tickets t
  JOIN shipyard_inbound_lines l ON l.line_id = t.inbound_line_id
  JOIN shipyard_inbound_manifests m ON m.manifest_id = l.manifest_id
  JOIN bins b ON b.bin_id = t.assigned_bin_id
  JOIN zones z ON z.zone_id = b.zone_id
"""


def _decimal_text(value: Any) -> str | None:
    if value is None:
        return None
    return f"{Decimal(str(value)):.3f}"


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _location_path(zone_code: Any, bin_code: Any) -> str:
    parts = [str(value).strip() for value in (zone_code, bin_code) if value]
    return " / ".join(dict.fromkeys(parts))


def _ticket_payload(row) -> dict[str, Any]:    return {
        "ticket_id": str(row.ticket_id),
        "ticket_no": row.ticket_no,
        "inbound_line_id": str(row.inbound_line_id),
        "item_id": row.item_id,
        "manifest_id": str(row.manifest_id),
        "manifest_no": row.manifest_no,
        "warehouse_id": int(row.warehouse_id),
        "status": row.status,
        "declared_quantity": _decimal_text(row.declared_quantity),
        "received_quantity": _decimal_text(row.received_quantity),
        "on_hand_quantity": _decimal_text(row.on_hand_quantity),
        "expected_pallet_count": row.expected_pallet_count,
        "assigned_bin_id": row.assigned_bin_id,
        "bin_code": row.bin_code,
        "zone_code": row.zone_code,
        "zone_name": row.zone_name,
        "zone_type": row.zone_type,
        "location_path_snapshot": row.location_path_snapshot,
        "stock_lot_number": row.stock_lot_number,
        "part_index": row.part_index,
        "split_from_ticket_id": (
            str(row.split_from_ticket_id) if row.split_from_ticket_id else None
        ),
        "quarantined_at": _iso(row.quarantined_at),
        "quarantine_reason": row.quarantine_reason,
        "created_at": _iso(row.created_at),
    }


def _pallet_payload(row) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "pallet_id": str(row.pallet_id),
        "tag_suffix": row.tag_suffix,
        "status": row.status,
        "received_by": row.received_by,
        "received_at": _iso(row.received_at),
    }


def _ticket_pallets(db, ticket_id: str):
    return db.execute(
        text(
            """
            SELECT pallet_id, tag_suffix, status, received_by, received_at
              FROM shipyard_pallet_units
             WHERE ticket_id = :ticket_id
             ORDER BY created_at, pallet_id
            """
        ),
        {"ticket_id": ticket_id},
    ).fetchall()


def _locked_ticket(db, *, warehouse_id: int, ticket_id: str):
    row = db.execute(
        text(
            _TICKET_SELECT
            + " WHERE t.ticket_id = :ticket_id"
            "   AND m.warehouse_id = :warehouse_id"
            "   AND m.status <> :void_status"
            "   FOR UPDATE OF t"
        ),
        {
            "ticket_id": ticket_id,
            "warehouse_id": warehouse_id,
            "void_status": SHIPYARD_MANIFEST_VOID,
        },
    ).fetchone()
    if row is None:
        raise TicketNotFoundError("票货不存在")
    return row


def _quarantine_bin(db, *, warehouse_id: int):
    """The warehouse's quarantine bin; quarantine is a place, not a fallback."""

    row = db.execute(
        text(
            """
            SELECT b.bin_id, b.bin_code, z.zone_id, z.zone_code, z.zone_name
              FROM bins b
              JOIN zones z ON z.zone_id = b.zone_id
             WHERE b.warehouse_id = :warehouse_id
               AND z.warehouse_id = :warehouse_id
               AND z.zone_type = :zone_type
               AND COALESCE(z.is_active, TRUE) = TRUE
               AND COALESCE(b.is_active, TRUE) = TRUE
             ORDER BY z.zone_code, b.bin_code, b.bin_id
             LIMIT 1
            """
        ),
        {
            "warehouse_id": warehouse_id,
            "zone_type": QUARANTINE_ZONE_TYPE,
        },
    ).fetchone()
    if row is None:
        raise QuarantineZoneMissingError(
            "仓库还没有隔离区，请先在区域配置里建一个隔离区（含至少一个库位）",
            {"warehouse_id": warehouse_id, "zone_type": QUARANTINE_ZONE_TYPE},
        )
    return row


def _release_bin(db, *, warehouse_id: int, bin_id: int):
    row = db.execute(
        text(
            """
            SELECT b.bin_id, b.bin_code, COALESCE(b.is_active, TRUE) AS is_active,
                   z.zone_id, z.zone_code, z.zone_name, z.zone_type,
                   COALESCE(z.is_active, TRUE) AS zone_active
              FROM bins b
              JOIN zones z ON z.zone_id = b.zone_id
             WHERE b.bin_id = :bin_id
               AND b.warehouse_id = :warehouse_id
               AND z.warehouse_id = :warehouse_id
            """
        ),
        {"bin_id": bin_id, "warehouse_id": warehouse_id},
    ).fetchone()
    if row is None:
        raise QuarantineReleaseBinNotFoundError(
            "库位不存在或不属于当前仓库", {"bin_id": bin_id}
        )
    if not row.is_active or not row.zone_active:
        raise QuarantineReleaseBinError(
            "库位或所在区域已停用", {"bin_id": bin_id, "bin_code": row.bin_code}
        )
    if row.zone_type == QUARANTINE_ZONE_TYPE:
        raise QuarantineReleaseBinError(
            "质检合格要回到正常区域，不能选隔离区库位",
            {"bin_id": bin_id, "zone_type": row.zone_type},
        )
    return row


def create_quarantine(
    db,
    *,
    warehouse_id: int,
    ticket_id: str,
    quantity: Decimal,
    reason: str,
    actor: str,
) -> dict[str, Any]:
    """Split ``quantity`` off one ticket into a new ``QUARANTINED`` ticket."""

    ticket = _locked_ticket(
        db, warehouse_id=warehouse_id, ticket_id=ticket_id
    )
    if ticket.status not in QUARANTINE_SOURCE_STATUSES:
        raise TicketStateError(
            "只有已入库的票货可以隔离",
            {
                "ticket_id": str(ticket.ticket_id),
                "ticket_no": ticket.ticket_no,
                "status": ticket.status,
                "allowed_statuses": list(QUARANTINE_SOURCE_STATUSES),
            },
        )

    wanted = Decimal(quantity).quantize(_QUANTUM)
    on_hand = Decimal(ticket.on_hand_quantity)
    received = Decimal(ticket.received_quantity)
    declared = Decimal(ticket.declared_quantity)
    if wanted > on_hand or wanted > received:
        raise QuarantineQuantityError(
            "隔离数量超过这张票的在库数量",
            {
                "ticket_id": str(ticket.ticket_id),
                "ticket_no": ticket.ticket_no,
                "quantity": _decimal_text(wanted),
                "on_hand_quantity": _decimal_text(on_hand),
                "received_quantity": _decimal_text(received),
            },
        )
    remaining_on_hand = on_hand - wanted
    remaining_declared = declared - wanted
    if remaining_on_hand <= 0 or remaining_declared <= 0:
        # 拆到 0 → 400: quarantining everything would empty the source ticket,
        # which the D-25 split rules forbid (a ticket must stay a ticket).
        raise QuarantineWouldEmptyTicketError(
            "不能把整张票都隔离：原票至少要留下一点",
            {
                "ticket_id": str(ticket.ticket_id),
                "ticket_no": ticket.ticket_no,
                "quantity": _decimal_text(wanted),
                "on_hand_quantity": _decimal_text(on_hand),
                "remaining_on_hand_quantity": _decimal_text(remaining_on_hand),
            },
        )

    bin_row = _quarantine_bin(db, warehouse_id=warehouse_id)

    # Serialise the part_index allocation of one inbound line. The same lock key
    # as the receipt-time split keeps the two paths from colliding.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"ticket-split:{ticket.inbound_line_id}"},
    )
    next_part = db.execute(
        text(
            """
            SELECT COALESCE(MAX(part_index), 0) + 1
              FROM shipyard_cargo_tickets
             WHERE inbound_line_id = :line_id
            """
        ),
        {"line_id": str(ticket.inbound_line_id)},
    ).scalar_one()

    suffix = uuid.uuid4().hex[:12].upper()
    ticket_no = f"SY-{datetime.now(UTC):%Y%m%d}-{suffix}"
    location_path = _location_path(bin_row.zone_code, bin_row.bin_code)
    new_ticket = db.execute(
        text(
            """
            INSERT INTO shipyard_cargo_tickets
                (ticket_no, inbound_line_id, item_id,
                 declared_quantity, received_quantity, on_hand_quantity,
                 expected_pallet_count, assigned_bin_id,
                 location_path_snapshot, stock_lot_number,
                 status, shortage_status, part_index, split_from_ticket_id,
                 quarantined_at, quarantine_reason, created_by)
            VALUES
                (:ticket_no, :inbound_line_id, :item_id,
                 :declared_quantity, :received_quantity, :on_hand_quantity,
                 :expected_pallet_count, :assigned_bin_id,
                 :location_path_snapshot, :stock_lot_number,
                 :status, :shortage_status, :part_index, :split_from_ticket_id,
                 NOW(), :quarantine_reason, :created_by)
            RETURNING ticket_id, ticket_no, part_index
            """
        ),
        {
            "ticket_no": ticket_no,
            "inbound_line_id": str(ticket.inbound_line_id),
            "item_id": ticket.item_id,
            "declared_quantity": wanted,
            "received_quantity": wanted,
            "on_hand_quantity": wanted,
            "expected_pallet_count": 1,
            "assigned_bin_id": bin_row.bin_id,
            "location_path_snapshot": location_path,
            "stock_lot_number": str(uuid.uuid4()),
            "status": SHIPYARD_TICKET_QUARANTINED,
            "shortage_status": SHIPYARD_SHORTAGE_NONE,
            "part_index": next_part,
            "split_from_ticket_id": str(ticket.ticket_id),
            "quarantine_reason": reason,
            "created_by": actor,
        },
    ).fetchone()

    # The bad share is one physical pallet of its own: the outbound scan path
    # works on pallets, and REJECT has to be able to mark it OUTBOUND.
    pallet = db.execute(
        text(
            """
            INSERT INTO shipyard_pallet_units
                (ticket_id, tag_suffix, label_fields, status,
                 received_by, received_at)
            VALUES
                (:ticket_id, :tag_suffix, '{}'::jsonb, :status,
                 :received_by, NOW())
            RETURNING pallet_id, tag_suffix, status, received_by, received_at
            """
        ),
        {
            "ticket_id": str(new_ticket.ticket_id),
            "tag_suffix": QUARANTINE_PALLET_SUFFIX,
            "status": SHIPYARD_PALLET_STORED,
            "received_by": actor,
        },
    ).fetchone()

    db.execute(
        text(
            """
            UPDATE shipyard_cargo_tickets
               SET declared_quantity = :declared_quantity,
                   received_quantity = :received_quantity,
                   on_hand_quantity = :on_hand_quantity,
                   updated_at = NOW()
             WHERE ticket_id = :ticket_id
            """
        ),
        {
            "declared_quantity": remaining_declared,
            "received_quantity": received - wanted,
            "on_hand_quantity": remaining_on_hand,
            "ticket_id": str(ticket.ticket_id),
        },
    )

    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_TICKET_QUARANTINED,
        entity_type="shipyard_cargo_ticket",
        entity_id=0,
        user_id=actor,
        warehouse_id=warehouse_id,
        details={
            "source_ticket_id": str(ticket.ticket_id),
            "source_ticket_no": ticket.ticket_no,
            "quarantine_ticket_id": str(new_ticket.ticket_id),
            "quarantine_ticket_no": new_ticket.ticket_no,
            "manifest_id": str(ticket.manifest_id),
            "manifest_no": ticket.manifest_no,
            "quantity": _decimal_text(wanted),
            "reason": reason,
            "bin_id": bin_row.bin_id,
            "bin_code": bin_row.bin_code,
            "zone_code": bin_row.zone_code,
            "location_path_snapshot": location_path,
            "source_on_hand_after": _decimal_text(remaining_on_hand),
            "source_declared_after": _decimal_text(remaining_declared),
            "pallet_id": str(pallet.pallet_id),
            "tag_suffix": pallet.tag_suffix,
        },
    )
    db.commit()

    source = _locked_ticket(
        db, warehouse_id=warehouse_id, ticket_id=ticket_id
    )
    quarantine = _locked_ticket(
        db, warehouse_id=warehouse_id, ticket_id=str(new_ticket.ticket_id)
    )
    return {
        "quarantine": _ticket_payload(quarantine),
        "ticket": _ticket_payload(source),
        "pallet": _pallet_payload(pallet),
    }


def release_quarantine(
    db,
    *,
    warehouse_id: int,
    ticket_id: str,
    decision: str,
    reason: str,
    bin_id: int | None,
    actor: str,
) -> dict[str, Any]:
    """Resolve one quarantined ticket: pass back to stock or reject to factory."""

    ticket = _locked_ticket(
        db, warehouse_id=warehouse_id, ticket_id=ticket_id
    )
    if ticket.status != SHIPYARD_TICKET_QUARANTINED:
        raise QuarantineStateError(
            "只有隔离待检的票货可以处置",
            {
                "ticket_id": str(ticket.ticket_id),
                "ticket_no": ticket.ticket_no,
                "status": ticket.status,
            },
        )
    if decision not in QUARANTINE_DECISIONS:
        raise QuarantineStateError(
            "未知的处置决定",
            {"decision": decision, "allowed": list(QUARANTINE_DECISIONS)},
        )

    ledger_id = None
    if decision == PASS_DECISION:
        if bin_id is None:
            raise QuarantineReleaseBinError(
                "质检合格回库必须指定正常区域的库位",
                {"ticket_id": str(ticket.ticket_id)},
            )
        target = _release_bin(db, warehouse_id=warehouse_id, bin_id=int(bin_id))
        location_path = _location_path(target.zone_code, target.bin_code)
        db.execute(
            text(
                """
                UPDATE shipyard_cargo_tickets
                   SET status = :status,
                       assigned_bin_id = :bin_id,
                       location_path_snapshot = :location_path,
                       quarantined_at = NULL,
                       updated_at = NOW()
                 WHERE ticket_id = :ticket_id
                """
            ),
            {
                "status": SHIPYARD_TICKET_IN_STOCK,
                "bin_id": target.bin_id,
                "location_path": location_path,
                "ticket_id": str(ticket.ticket_id),
            },
        )
    else:
        on_hand = Decimal(ticket.on_hand_quantity)
        db.execute(
            text(
                """
                UPDATE shipyard_cargo_tickets
                   SET status = :status,
                       on_hand_quantity = 0,
                       updated_at = NOW()
                 WHERE ticket_id = :ticket_id
                """
            ),
            {
                "status": SHIPYARD_TICKET_CANCELLED,
                "ticket_id": str(ticket.ticket_id),
            },
        )
        if on_hand > 0:
            # 退厂出库: the rejected stock leaves the warehouse, so the ledger
            # carries a negative ADJUSTMENT down to zero.
            ledger = db.execute(
                text(
                    """
                    INSERT INTO shipyard_stock_ledger
                        (ticket_id, source_type, source_id, quantity_delta,
                         balance_after, warehouse_id, bin_id,
                         location_path_snapshot, actor)
                    VALUES
                        (:ticket_id, :source_type, :source_id, :quantity_delta,
                         0, :warehouse_id, :bin_id,
                         :location_path_snapshot, :actor)
                    RETURNING ledger_id
                    """
                ),
                {
                    "ticket_id": str(ticket.ticket_id),
                    "source_type": SHIPYARD_LEDGER_ADJUSTMENT,
                    "source_id": str(ticket.ticket_id),
                    "quantity_delta": -on_hand,
                    "warehouse_id": warehouse_id,
                    "bin_id": ticket.assigned_bin_id,
                    "location_path_snapshot": ticket.location_path_snapshot,
                    "actor": actor,
                },
            ).fetchone()
            ledger_id = str(ledger.ledger_id)
        # The quarantine pallet leaves with the goods; PASS keeps it STORED.
        db.execute(
            text(
                """
                UPDATE shipyard_pallet_units
                   SET status = :status, updated_at = NOW()
                 WHERE ticket_id = :ticket_id
                """
            ),
            {
                "status": SHIPYARD_PALLET_OUTBOUND,
                "ticket_id": str(ticket.ticket_id),
            },
        )
        location_path = ticket.location_path_snapshot

    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_TICKET_QUARANTINE_RESOLVED,
        entity_type="shipyard_cargo_ticket",
        entity_id=0,
        user_id=actor,
        warehouse_id=warehouse_id,
        details={
            "ticket_id": str(ticket.ticket_id),
            "ticket_no": ticket.ticket_no,
            "manifest_id": str(ticket.manifest_id),
            "manifest_no": ticket.manifest_no,
            "decision": decision,
            "reason": reason,
            "from_bin_id": ticket.assigned_bin_id,
            "from_location_path": ticket.location_path_snapshot,
            "to_location_path": location_path,
            "quantity": _decimal_text(ticket.on_hand_quantity),
            "quarantine_reason": ticket.quarantine_reason,
            "ledger_id": ledger_id,
            "pallet_status": (
                SHIPYARD_PALLET_OUTBOUND
                if decision == REJECT_DECISION
                else SHIPYARD_PALLET_STORED
            ),
        },
    )
    db.commit()

    resolved = _locked_ticket(
        db, warehouse_id=warehouse_id, ticket_id=ticket_id
    )
    pallets = _ticket_pallets(db, ticket_id)
    return {
        "ticket": _ticket_payload(resolved),
        "decision": decision,
        "ledger_id": ledger_id,
        "pallet": _pallet_payload(pallets[0]) if pallets else None,
    }
