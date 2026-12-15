"""Ticket splits (D-25): one inbound line may own several cargo tickets.

When a receipt does not fit the source ticket's bin, the pallets that go
elsewhere become a *new* ticket on the same inbound line, with its own bin,
new ticket number, new stock lot and ``part_index``. The source ticket keeps
only what stays behind, so that

    SUM(declared_quantity) over the line's tickets == the line's plan

holds before and after every split. ``shipyard_ticket_splits`` records the
source ticket, the new ticket, the moved quantity, the pallet count, the
source balance after the split, the reason and the operator.

Quantity rule (task book item 4): a pallet's planned share is the line plan
divided by the ticket's pallet count, evenly; the last pallet takes the
rounding remainder so the shares add up to the plan exactly. A split pallet
is treated as fully received, so the moved quantity is both its declared and
its received quantity; the source keeps the rest of this receipt.

The split itself writes no stock ledger row (D-25 / task book item 8): the
receipt books the stock, the split only moves it between tickets.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any

from sqlalchemy import text

from constants import (
    ACTION_SHIPYARD_TICKET_SPLIT,
    SHIPYARD_MANIFEST_VOID,
    SHIPYARD_SHORTAGE_NONE,
    SHIPYARD_TICKET_IN_STOCK,
    SHIPYARD_TICKET_PARTIAL,
)
from services.audit_service import write_audit_log
from services.shipyard.errors import (
    BinInactiveError,
    PalletValidationError,
    ShipyardValidationError,
    TicketNotFoundError,
    TicketSplitEmptySourceError,
    TicketSplitSelectionError,
    TicketStateError,
)
from services.shipyard.inventory_query_service import get_ticket

_QUANTUM = Decimal("0.001")

_BIN_SELECT = """
SELECT b.bin_id, b.bin_code, b.warehouse_id,
       COALESCE(b.is_active, TRUE) AS is_active,
       z.zone_id, z.zone_code, z.zone_name
  FROM bins b
  JOIN zones z ON z.zone_id = b.zone_id
 WHERE b.bin_id = ANY(CAST(:bin_ids AS int[]))
"""


def _decimal_text(value: Any) -> str:
    if value is None:
        return "0.000"
    return f"{Decimal(str(value)):.3f}"


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _location_path(zone_code: Any, bin_code: Any) -> str:
    parts = [str(value).strip() for value in (zone_code, bin_code) if value]
    return " / ".join(dict.fromkeys(parts))


def _suffix_index(suffix: str) -> int:
    _, _, tail = suffix.partition("-")
    return int(tail)


def _pallet_shares(total: Decimal, pallet_count: int) -> list[Decimal]:
    """Split a plan evenly, the last pallet absorbing the rounding remainder."""

    base = (total / Decimal(pallet_count)).quantize(_QUANTUM, rounding=ROUND_DOWN)
    if base <= 0:
        raise PalletValidationError(
            "票货计划量不足以按托盘均分，不能拆票",
            {
                "declared_quantity": _decimal_text(total),
                "pallet_count": pallet_count,
            },
        )
    shares = [base] * pallet_count
    shares[-1] = total - base * (pallet_count - 1)
    return shares


def _observed_pallet_count(db, context, suffixes) -> int:
    """Pallet count of the line: declared count first, observed suffixes else."""

    rows = db.execute(
        text(
            """
            SELECT p.tag_suffix
              FROM shipyard_pallet_units p
              JOIN shipyard_cargo_tickets t ON t.ticket_id = p.ticket_id
             WHERE t.inbound_line_id = :line_id
               AND p.tag_suffix IS NOT NULL
            """
        ),
        {"line_id": str(context.line_id)},
    ).scalars().all()
    observed = [suffix for suffix in rows if suffix]
    observed.extend(suffix for suffix in suffixes if suffix)
    highest = max((_suffix_index(suffix) for suffix in observed), default=1)
    declared = context.expected_pallet_count or 0
    return max(int(declared), highest, 1)


def plan_ticket_splits(
    db,
    *,
    context,
    splits,
    suffixes,
    received_quantity: Decimal,
) -> list[dict[str, Any]]:
    """Validate ``splits`` and compute what each group takes off the ticket.

    Runs before anything is written, so a bad request changes nothing.
    """

    if not splits:
        return []

    submitted = [suffix for suffix in suffixes if suffix]
    seen: dict[str, str] = {}
    groups: list[dict[str, Any]] = []
    for index, request in enumerate(splits):
        group_suffixes: list[str] = []
        for raw in request.tag_suffixes:
            suffix = (raw or "").strip()
            if suffix not in submitted:
                raise PalletValidationError(
                    "拆票托盘必须是本次提交的托盘",
                    {"bin_id": request.bin_id, "tag_suffix": suffix},
                )
            if suffix in seen:
                raise PalletValidationError(
                    "同一托盘不能同时拆到两个库位",
                    {
                        "tag_suffix": suffix,
                        "first_bin_id": seen[suffix],
                        "second_bin_id": request.bin_id,
                    },
                )
            seen[suffix] = request.bin_id
            group_suffixes.append(suffix)
        groups.append(
            {
                "index": index,
                "bin_id": request.bin_id,
                "suffixes": group_suffixes,
                "reason": request.reason,
            }
        )

    bins = {
        row.bin_id: row
        for row in db.execute(
            text(_BIN_SELECT),
            {"bin_ids": [group["bin_id"] for group in groups]},
        ).fetchall()
    }
    for group in groups:
        row = bins.get(group["bin_id"])
        if row is None or row.warehouse_id != context.warehouse_id:
            raise ShipyardValidationError(
                "拆票目标库位不存在或不属于当前仓库",
                {
                    "bin_id": group["bin_id"],
                    "warehouse_id": context.warehouse_id,
                },
            )
        if not row.is_active:
            raise BinInactiveError(
                "拆票目标库位已停用",
                {"bin_id": row.bin_id, "bin_code": row.bin_code},
            )
        group["bin_code"] = row.bin_code
        group["location_path"] = _location_path(row.zone_code, row.bin_code)

    pallet_count = _observed_pallet_count(db, context, suffixes)
    shares = _pallet_shares(Decimal(context.line_declared_quantity), pallet_count)
    for group in groups:
        group["declared"] = sum(
            (shares[_suffix_index(suffix) - 1] for suffix in group["suffixes"]),
            Decimal(0),
        )
        group["received"] = group["declared"]
        group["pallet_count"] = len(group["suffixes"])

    split_declared = sum((group["declared"] for group in groups), Decimal(0))
    split_received = sum((group["received"] for group in groups), Decimal(0))
    remaining_declared = Decimal(context.declared_quantity) - split_declared
    if remaining_declared <= 0:
        raise TicketSplitEmptySourceError(
            "拆票后原票计划量必须大于 0，不允许把原票拆空",
            {
                "ticket_id": str(context.ticket_id),
                "reason": "DECLARED",
                "declared_quantity": _decimal_text(context.declared_quantity),
                "split_quantity": _decimal_text(split_declared),
            },
        )
    remaining_received = Decimal(received_quantity) - split_received
    if remaining_received <= 0:
        raise TicketSplitEmptySourceError(
            "本次实收全部被拆走，原票必须保留本次收货数量",
            {
                "ticket_id": str(context.ticket_id),
                "reason": "RECEIVED",
                "received_quantity": _decimal_text(received_quantity),
                "split_quantity": _decimal_text(split_received),
            },
        )
    return groups


def apply_ticket_splits(
    db,
    *,
    context,
    groups,
    pallet_ids_by_suffix: dict[str, Any],
    received_by: str,
    source_declared: Decimal,
    source_received: Decimal,
    source_on_hand: Decimal,
    device_id: str | None = None,
) -> list[dict[str, Any]]:
    """Create the split tickets, move their pallets and shrink the source.

    ``source_*`` are the source ticket's quantities *after* this receipt has
    been booked; every group takes its share off them.
    """

    if not groups:
        return []

    # Serialise the part_index allocation of one inbound line.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"ticket-split:{context.line_id}"},
    )
    next_part = db.execute(
        text(
            """
            SELECT COALESCE(MAX(part_index), 0) + 1
              FROM shipyard_cargo_tickets
             WHERE inbound_line_id = :line_id
            """
        ),
        {"line_id": str(context.line_id)},
    ).scalar_one()

    declared = Decimal(source_declared)
    received = Decimal(source_received)
    on_hand = Decimal(source_on_hand)
    applied: list[dict[str, Any]] = []
    for offset, group in enumerate(groups):
        quantity = group["received"]
        declared -= group["declared"]
        received -= quantity
        on_hand -= quantity
        if declared <= 0:
            raise TicketSplitEmptySourceError(
                "拆票后原票计划量必须大于 0，不允许把原票拆空",
                {"ticket_id": str(context.ticket_id), "reason": "DECLARED"},
            )
        suffix = uuid.uuid4().hex[:12].upper()
        ticket_no = f"SY-{datetime.now(UTC):%Y%m%d}-{suffix}"
        status = (
            SHIPYARD_TICKET_IN_STOCK
            if quantity >= group["declared"]
            else SHIPYARD_TICKET_PARTIAL
        )
        new_ticket = db.execute(
            text(
                """
                INSERT INTO shipyard_cargo_tickets
                    (ticket_no, inbound_line_id, item_id,
                     declared_quantity, received_quantity, on_hand_quantity,
                     expected_pallet_count, assigned_bin_id,
                     location_path_snapshot,
                     stock_lot_number, status, shortage_status,
                     part_index, split_from_ticket_id, created_by)
                VALUES
                    (:ticket_no, :inbound_line_id, :item_id,
                     :declared_quantity, :received_quantity, :on_hand_quantity,
                     :expected_pallet_count, :assigned_bin_id,
                     :location_path_snapshot,
                     :stock_lot_number, :status, :shortage_status,
                     :part_index, :split_from_ticket_id, :created_by)
                RETURNING ticket_id, ticket_no, part_index
                """
            ),
            {
                "ticket_no": ticket_no,
                "inbound_line_id": str(context.inbound_line_id),
                "item_id": getattr(context, "item_id", None),
                "declared_quantity": group["declared"],
                "received_quantity": quantity,
                "on_hand_quantity": quantity,
                "expected_pallet_count": group["pallet_count"],
                "assigned_bin_id": group["bin_id"],
                "location_path_snapshot": group["location_path"],
                "stock_lot_number": str(uuid.uuid4()),
                "status": status,
                "shortage_status": SHIPYARD_SHORTAGE_NONE,
                "part_index": next_part + offset,
                "split_from_ticket_id": str(context.ticket_id),
                "created_by": received_by,
            },
        ).fetchone()
        pallet_ids = [
            pallet_ids_by_suffix[suffix] for suffix in group["suffixes"]
        ]
        db.execute(
            text(
                """
                UPDATE shipyard_pallet_units
                   SET ticket_id = :ticket_id, updated_at = NOW()
                 WHERE pallet_id = ANY(CAST(:pallet_ids AS uuid[]))
                """
            ),
            {
                "ticket_id": str(new_ticket.ticket_id),
                "pallet_ids": [str(pallet_id) for pallet_id in pallet_ids],
            },
        )
        split = db.execute(
            text(
                """
                INSERT INTO shipyard_ticket_splits
                    (warehouse_id, source_ticket_id, new_ticket_id,
                     quantity, pallet_count, source_balance_after,
                     reason, split_by)
                VALUES
                    (:warehouse_id, :source_ticket_id, :new_ticket_id,
                     :quantity, :pallet_count, :source_balance_after,
                     :reason, :split_by)
                RETURNING split_id, split_at
                """
            ),
            {
                "warehouse_id": context.warehouse_id,
                "source_ticket_id": str(context.ticket_id),
                "new_ticket_id": str(new_ticket.ticket_id),
                "quantity": group["declared"],
                "pallet_count": group["pallet_count"],
                "source_balance_after": declared,
                "reason": group["reason"],
                "split_by": received_by,
            },
        ).fetchone()
        write_audit_log(
            db,
            action_type=ACTION_SHIPYARD_TICKET_SPLIT,
            entity_type="shipyard_cargo_ticket",
            entity_id=0,
            user_id=received_by,
            warehouse_id=context.warehouse_id,
            device_id=device_id,
            details={
                "split_id": str(split.split_id),
                "source_ticket_id": str(context.ticket_id),
                "source_ticket_no": context.ticket_no,
                "new_ticket_id": str(new_ticket.ticket_id),
                "new_ticket_no": new_ticket.ticket_no,
                "manifest_id": str(context.manifest_id),
                "quantity": _decimal_text(group["declared"]),
                "pallet_count": group["pallet_count"],
                "tag_suffixes": group["suffixes"],
                "bin_id": group["bin_id"],
                "location_path_snapshot": group["location_path"],
                "source_balance_after": _decimal_text(declared),
                "reason": group["reason"],
            },
        )
        applied.append(
            {
                "split_id": str(split.split_id),
                "source_ticket_id": str(context.ticket_id),
                "source_ticket_no": context.ticket_no,
                "new_ticket_id": str(new_ticket.ticket_id),
                "new_ticket_no": new_ticket.ticket_no,
                "part_index": new_ticket.part_index,
                "quantity": _decimal_text(group["declared"]),
                "pallet_count": group["pallet_count"],
                "tag_suffixes": list(group["suffixes"]),
                "bin_id": group["bin_id"],
                "bin_code": group["bin_code"],
                "location_path_snapshot": group["location_path"],
                "source_balance_after": _decimal_text(declared),
                "reason": group["reason"],
                "split_by": received_by,
                "split_at": _iso(split.split_at),
            }
        )

    db.execute(
        text(
            """
            UPDATE shipyard_cargo_tickets
               SET declared_quantity = :declared_quantity,
                   received_quantity = :received_quantity,
                   on_hand_quantity = :on_hand_quantity,
                   expected_pallet_count = CASE
                       WHEN expected_pallet_count IS NULL THEN NULL
                       ELSE GREATEST(expected_pallet_count - :moved_pallets, 1)
                   END,
                   updated_at = NOW()
             WHERE ticket_id = :ticket_id
            """
        ),
        {
            "ticket_id": str(context.ticket_id),
            "declared_quantity": declared,
            "received_quantity": received,
            "on_hand_quantity": on_hand,
            "moved_pallets": sum(
                group["pallet_count"] for group in groups
            ),
        },
    )
    return applied


# --------------------------------------------------------------------------- #
# B68 / D-44: manual split of an in-stock ticket by pallet selection
# --------------------------------------------------------------------------- #

MANUAL_SPLIT_STATUSES = (SHIPYARD_TICKET_IN_STOCK, SHIPYARD_TICKET_PARTIAL)


def _manual_split_ticket(db, *, warehouse_id: int, ticket_id: str):
    return db.execute(
        text(
            """
            SELECT t.ticket_id, t.ticket_no, t.inbound_line_id, t.item_id,
                   t.declared_quantity, t.received_quantity,
                   t.on_hand_quantity, t.expected_pallet_count,
                   t.assigned_bin_id, t.location_path_snapshot,
                   t.stock_lot_number, t.status, t.shortage_status,
                   m.manifest_id, m.warehouse_id
              FROM shipyard_cargo_tickets t
              JOIN shipyard_inbound_lines l
                ON l.line_id = t.inbound_line_id
              JOIN shipyard_inbound_manifests m
                ON m.manifest_id = l.manifest_id
             WHERE t.ticket_id = :ticket_id
               AND m.warehouse_id = :warehouse_id
               AND m.status <> :void_status
             FOR UPDATE OF t
            """
        ),
        {
            "ticket_id": ticket_id,
            "warehouse_id": warehouse_id,
            "void_status": SHIPYARD_MANIFEST_VOID,
        },
    ).fetchone()


def _selected_suffixes(tag_suffixes) -> list[str]:
    selected: list[str] = []
    seen: set[str] = set()
    for raw in tag_suffixes:
        suffix = (raw or "").strip()
        if not suffix:
            raise TicketSplitSelectionError(
                "拆票托盘后缀不能为空",
                {"tag_suffix": raw},
            )
        if suffix in seen:
            raise TicketSplitSelectionError(
                "同一托盘不能重复选择",
                {"tag_suffix": suffix},
            )
        seen.add(suffix)
        selected.append(suffix)
    if not selected:
        raise TicketSplitSelectionError("至少选择一托才能拆票", {})
    return selected


def split_ticket_manually(
    db,
    *,
    warehouse_id: int,
    ticket_id: str,
    tag_suffixes,
    reason: str,
    split_by: str,
    device_id: str | None = None,
) -> dict[str, Any]:
    """Split an in-stock ticket into two tickets by pallet selection (D-44).

    The caller names pallets that belong to the ticket. Their quantity is the
    sum of the pallets' shares of the ticket's on-hand quantity (the same
    even-share algorithm as receipt-time splits, the last pallet in suffix
    order absorbing the rounding remainder). The new ticket keeps the source's
    inbound line, bin, location, status and split lineage; the selected pallet
    rows move to it; the source keeps the rest and its three quantities shrink
    by the moved quantity, so ``SUM`` over the line's tickets is unchanged.

    No stock ledger row is written: the pallets were already booked by the
    receipt, this only moves them between tickets. One
    ``shipyard_ticket_splits`` row and one audit entry are written.
    """

    ticket = _manual_split_ticket(
        db, warehouse_id=warehouse_id, ticket_id=ticket_id
    )
    if ticket is None:
        raise TicketNotFoundError("票货不存在")
    if ticket.status not in MANUAL_SPLIT_STATUSES:
        raise TicketStateError(
            "当前票货状态不允许手动拆票",
            {
                "ticket_id": str(ticket.ticket_id),
                "status": ticket.status,
                "allowed_statuses": list(MANUAL_SPLIT_STATUSES),
            },
        )

    selected = _selected_suffixes(tag_suffixes)
    pallet_rows = db.execute(
        text(
            """
            SELECT pallet_id, tag_suffix
              FROM shipyard_pallet_units
             WHERE ticket_id = :ticket_id
               AND tag_suffix IS NOT NULL
             ORDER BY pallet_id
            """
        ),
        {"ticket_id": str(ticket.ticket_id)},
    ).fetchall()
    pallets_by_suffix = {row.tag_suffix: row for row in pallet_rows}
    for suffix in selected:
        if suffix not in pallets_by_suffix:
            raise TicketSplitSelectionError(
                "所选的托盘不属于该票",
                {
                    "ticket_id": str(ticket.ticket_id),
                    "tag_suffix": suffix,
                    "available_tag_suffixes": sorted(pallets_by_suffix),
                },
            )
    ordered = sorted(
        pallets_by_suffix.values(),
        key=lambda row: _suffix_index(row.tag_suffix),
    )
    if len(selected) >= len(ordered):
        raise TicketSplitSelectionError(
            "不允许把原票拆空",
            {
                "ticket_id": str(ticket.ticket_id),
                "selected_tag_suffixes": selected,
                "available_tag_suffixes": sorted(pallets_by_suffix),
            },
        )

    shares = _pallet_shares(
        Decimal(ticket.on_hand_quantity), len(ordered)
    )
    share_by_suffix = {
        row.tag_suffix: shares[index]
        for index, row in enumerate(ordered)
    }
    quantity = sum(
        (share_by_suffix[suffix] for suffix in selected), Decimal(0)
    )
    remaining_declared = Decimal(ticket.declared_quantity) - quantity
    remaining_received = Decimal(ticket.received_quantity) - quantity
    remaining_on_hand = Decimal(ticket.on_hand_quantity) - quantity
    if min(remaining_declared, remaining_received, remaining_on_hand) <= 0:
        raise TicketSplitSelectionError(
            "不允许把原票拆空",
            {
                "ticket_id": str(ticket.ticket_id),
                "selected_tag_suffixes": selected,
                "remaining_declared": _decimal_text(remaining_declared),
                "remaining_received": _decimal_text(remaining_received),
                "remaining_on_hand": _decimal_text(remaining_on_hand),
            },
        )

    # Serialise part_index allocation with receipt-time splits of the line.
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

    ticket_no = (
        f"SY-{datetime.now(UTC):%Y%m%d}-{uuid.uuid4().hex[:12].upper()}"
    )
    new_ticket = db.execute(
        text(
            """
            INSERT INTO shipyard_cargo_tickets
                (ticket_no, inbound_line_id, item_id,
                 declared_quantity, received_quantity, on_hand_quantity,
                 expected_pallet_count, assigned_bin_id,
                 location_path_snapshot, stock_lot_number, status,
                 shortage_status, part_index, split_from_ticket_id,
                 created_by)
            VALUES
                (:ticket_no, :inbound_line_id, :item_id,
                 :declared_quantity, :received_quantity, :on_hand_quantity,
                 :expected_pallet_count, :assigned_bin_id,
                 :location_path_snapshot, :stock_lot_number, :status,
                 :shortage_status, :part_index, :split_from_ticket_id,
                 :created_by)
            RETURNING ticket_id, ticket_no, part_index
            """
        ),
        {
            "ticket_no": ticket_no,
            "inbound_line_id": str(ticket.inbound_line_id),
            "item_id": ticket.item_id,
            "declared_quantity": quantity,
            "received_quantity": quantity,
            "on_hand_quantity": quantity,
            "expected_pallet_count": len(selected),
            "assigned_bin_id": ticket.assigned_bin_id,
            "location_path_snapshot": ticket.location_path_snapshot,
            # ``stock_lot_number`` is globally UNIQUE, so the split ticket gets
            # its own lot like receipt-time splits do; the bin, location and
            # the pallets' batch_no are what "同批次" carries over.
            "stock_lot_number": str(uuid.uuid4()),
            "status": ticket.status,
            "shortage_status": SHIPYARD_SHORTAGE_NONE,
            "part_index": next_part,
            "split_from_ticket_id": str(ticket.ticket_id),
            "created_by": split_by,
        },
    ).fetchone()

    pallet_ids = [
        str(pallets_by_suffix[suffix].pallet_id) for suffix in selected
    ]
    db.execute(
        text(
            """
            UPDATE shipyard_pallet_units
               SET ticket_id = :ticket_id, updated_at = NOW()
             WHERE pallet_id = ANY(CAST(:pallet_ids AS uuid[]))
            """
        ),
        {
            "ticket_id": str(new_ticket.ticket_id),
            "pallet_ids": pallet_ids,
        },
    )

    split = db.execute(
        text(
            """
            INSERT INTO shipyard_ticket_splits
                (warehouse_id, source_ticket_id, new_ticket_id,
                 quantity, pallet_count, source_balance_after,
                 reason, split_by)
            VALUES
                (:warehouse_id, :source_ticket_id, :new_ticket_id,
                 :quantity, :pallet_count, :source_balance_after,
                 :reason, :split_by)
            RETURNING split_id, split_at
            """
        ),
        {
            "warehouse_id": warehouse_id,
            "source_ticket_id": str(ticket.ticket_id),
            "new_ticket_id": str(new_ticket.ticket_id),
            "quantity": quantity,
            "pallet_count": len(selected),
            "source_balance_after": remaining_declared,
            "reason": reason,
            "split_by": split_by,
        },
    ).fetchone()

    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_TICKET_SPLIT,
        entity_type="shipyard_cargo_ticket",
        entity_id=0,
        user_id=split_by,
        warehouse_id=warehouse_id,
        device_id=device_id,
        details={
            "split_id": str(split.split_id),
            "source_ticket_id": str(ticket.ticket_id),
            "source_ticket_no": ticket.ticket_no,
            "new_ticket_id": str(new_ticket.ticket_id),
            "new_ticket_no": new_ticket.ticket_no,
            "manifest_id": str(ticket.manifest_id),
            "quantity": _decimal_text(quantity),
            "pallet_count": len(selected),
            "tag_suffixes": selected,
            "bin_id": ticket.assigned_bin_id,
            "location_path_snapshot": ticket.location_path_snapshot,
            "source_balance_after": _decimal_text(remaining_declared),
            "reason": reason,
            "source_ticket_status": ticket.status,
        },
    )

    db.execute(
        text(
            """
            UPDATE shipyard_cargo_tickets
               SET declared_quantity = :declared_quantity,
                   received_quantity = :received_quantity,
                   on_hand_quantity = :on_hand_quantity,
                   expected_pallet_count = CASE
                       WHEN expected_pallet_count IS NULL THEN NULL
                       ELSE GREATEST(
                           expected_pallet_count - :moved_pallets, 1
                       )
                   END,
                   updated_at = NOW()
             WHERE ticket_id = :ticket_id
            """
        ),
        {
            "ticket_id": str(ticket.ticket_id),
            "declared_quantity": remaining_declared,
            "received_quantity": remaining_received,
            "on_hand_quantity": remaining_on_hand,
            "moved_pallets": len(selected),
        },
    )
    db.commit()

    source_payload = get_ticket(
        db, warehouse_id=warehouse_id, ticket_id=str(ticket.ticket_id)
    )
    new_payload = get_ticket(
        db, warehouse_id=warehouse_id, ticket_id=str(new_ticket.ticket_id)
    )
    if source_payload is None or new_payload is None:  # pragma: no cover
        raise TicketNotFoundError("票货不存在")
    return {
        "split": {
            "split_id": str(split.split_id),
            "source_ticket_id": str(ticket.ticket_id),
            "source_ticket_no": ticket.ticket_no,
            "new_ticket_id": str(new_ticket.ticket_id),
            "new_ticket_no": new_ticket.ticket_no,
            "part_index": new_ticket.part_index,
            "quantity": _decimal_text(quantity),
            "pallet_count": len(selected),
            "tag_suffixes": selected,
            "bin_id": ticket.assigned_bin_id,
            "location_path_snapshot": ticket.location_path_snapshot,
            "source_balance_after": _decimal_text(remaining_declared),
            "reason": reason,
            "split_by": split_by,
            "split_at": _iso(split.split_at),
        },
        "source_ticket": source_payload,
        "new_ticket": new_payload,
    }


def splits_for_receipt(db, receipt) -> list[dict[str, Any]]:
    """Split records written in the same transaction as ``receipt``.

    ``split_at`` and ``received_at`` both default to NOW(), which PostgreSQL
    freezes per transaction, so the two timestamps identify one receipt even
    when the source ticket is split again later.
    """

    rows = db.execute(
        text(
            """
            SELECT s.split_id, s.source_ticket_id, s.new_ticket_id,
                   s.quantity, s.pallet_count, s.source_balance_after,
                   s.reason, s.split_by, s.split_at,
                   t.ticket_no AS new_ticket_no, t.part_index,
                   b.bin_code, t.location_path_snapshot
              FROM shipyard_ticket_splits s
              JOIN shipyard_cargo_tickets t ON t.ticket_id = s.new_ticket_id
              JOIN bins b ON b.bin_id = t.assigned_bin_id
             WHERE s.source_ticket_id = :ticket_id
               AND s.split_at = :split_at
             ORDER BY s.split_at, t.part_index
            """
        ),
        {
            "ticket_id": str(receipt.ticket_id),
            "split_at": receipt.received_at,
        },
    ).fetchall()
    return [
        {
            "split_id": str(row.split_id),
            "source_ticket_id": str(row.source_ticket_id),
            "new_ticket_id": str(row.new_ticket_id),
            "new_ticket_no": row.new_ticket_no,
            "part_index": row.part_index,
            "quantity": _decimal_text(row.quantity),
            "pallet_count": int(row.pallet_count),
            "source_balance_after": _decimal_text(row.source_balance_after),
            "bin_code": row.bin_code,
            "location_path_snapshot": row.location_path_snapshot,
            "reason": row.reason,
            "split_by": row.split_by,
            "split_at": _iso(row.split_at),
        }
        for row in rows
    ]
