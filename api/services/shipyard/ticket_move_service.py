"""Shipyard bin relocation: bin list, ticket move and move history (B24).

A move only rewrites the ticket's put-away location. Quantities, ticket
status, pallets, outbound tasks and the stock ledger are intentionally left
untouched; every move leaves one row in ``shipyard_ticket_moves`` and one
audit entry.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from constants import (
    ACTION_SHIPYARD_TICKET_MOVED,
    SHIPYARD_MANIFEST_VOID,
    SHIPYARD_TICKET_IN_STOCK,
    SHIPYARD_TICKET_PARTIAL,
)
from services.audit_service import write_audit_log
from services.shipyard.errors import (
    BinInactiveError,
    BinNotFoundError,
    TicketMoveNoopError,
    TicketMoveNotAllowedError,
    TicketNotFoundError,
)
from services.shipyard.inventory_query_service import get_ticket

MOVE_ALLOWED_STATUSES = (SHIPYARD_TICKET_IN_STOCK, SHIPYARD_TICKET_PARTIAL)

_BIN_COLUMNS = """
       b.bin_id, b.bin_code, COALESCE(b.is_active, TRUE) AS is_active,
       z.zone_id, z.zone_code, z.zone_name, z.zone_type
"""

# Active zone-ship mappings that cover "now", deduplicated and sorted (B44 /
# D-28). A bin with no live mapping gets an empty array.
_MAPPED_SHIPS_COLUMN = """
       ARRAY(
           SELECT DISTINCT m.ship_no
             FROM shipyard_zone_ship_mappings m
            WHERE m.bin_id = b.bin_id
              AND m.status = 'ACTIVE'
              AND m.effective_from <= NOW()
              AND (m.effective_to IS NULL OR m.effective_to > NOW())
            ORDER BY m.ship_no
       ) AS mapped_ship_nos
"""

_MOVE_SELECT = """
SELECT m.move_id, m.warehouse_id, m.ticket_id,
       m.from_bin_id, m.to_bin_id,
       m.from_location_path, m.to_location_path,
       m.reason, m.moved_by, m.moved_at
  FROM shipyard_ticket_moves m
"""


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _location_path(zone_code: Any, bin_code: Any) -> str:
    parts = [str(value).strip() for value in (zone_code, bin_code) if value]
    return " / ".join(dict.fromkeys(parts))


def _bin_payload(row) -> dict[str, Any]:
    return {
        "bin_id": row.bin_id,
        "bin_code": row.bin_code,
        "zone_id": row.zone_id,
        "zone_code": row.zone_code,
        "zone_name": row.zone_name,
        "zone_type": row.zone_type,
        "is_active": bool(row.is_active),
        "location_path": _location_path(row.zone_code, row.bin_code),
        "mapped_ship_nos": list(row.mapped_ship_nos or []),
    }


def _move_payload(row) -> dict[str, Any]:
    return {
        "move_id": str(row.move_id),
        "warehouse_id": row.warehouse_id,
        "ticket_id": str(row.ticket_id),
        "from_bin_id": row.from_bin_id,
        "to_bin_id": row.to_bin_id,
        "from_location_path": row.from_location_path,
        "to_location_path": row.to_location_path,
        "reason": row.reason,
        "moved_by": row.moved_by,
        "moved_at": _iso(row.moved_at),
    }


def _query_bins(
    db, *, warehouse_id: int, include_inactive: bool
) -> list[dict[str, Any]]:
    """Bins of one warehouse; inactive zones are always excluded."""

    # Only fixed SQL fragments are interpolated; warehouse_id is bound.
    active_filter = "" if include_inactive else (
        "   AND COALESCE(b.is_active, TRUE) = TRUE\n"
    )
    query = (
        "SELECT\n"  # nosec B608
        + _BIN_COLUMNS
        + ","
        + _MAPPED_SHIPS_COLUMN
        + "  FROM bins b\n"
        "  JOIN zones z ON z.zone_id = b.zone_id\n"
        " WHERE b.warehouse_id = :warehouse_id\n"
        "   AND COALESCE(z.is_active, TRUE) = TRUE\n"
        + active_filter
        + " ORDER BY z.zone_code, b.bin_code, b.bin_id\n"
    )
    rows = db.execute(
        text(query), {"warehouse_id": warehouse_id}
    ).fetchall()
    return [_bin_payload(row) for row in rows]


def list_bins(
    db,
    *,
    warehouse_id: int,
    include_inactive: bool = False,
) -> dict[str, Any]:
    """Bins of one warehouse, active only unless explicitly requested."""

    return {
        "bins": _query_bins(
            db, warehouse_id=warehouse_id, include_inactive=include_inactive
        )
    }


def list_receiving_bins(db, *, warehouse_id: int) -> dict[str, Any]:
    """Bins a receiver may put cargo into (B43).

    Same query as ``list_bins`` with ``include_inactive=False``: the
    receiving screen only offers places cargo can actually go, so
    inactive bins and bins in inactive zones are both hidden. The
    permission gate differs (``inbound`` instead of ``inventory``).
    """

    return {
        "bins": _query_bins(db, warehouse_id=warehouse_id, include_inactive=False)
    }


def _locked_ticket(db, *, warehouse_id: int, ticket_id: str):
    return db.execute(
        text(
            """
            SELECT t.ticket_id, t.ticket_no, t.status, t.assigned_bin_id,
                   t.location_path_snapshot, m.warehouse_id
              FROM shipyard_cargo_tickets t
              JOIN shipyard_inbound_lines l ON l.line_id = t.inbound_line_id
              JOIN shipyard_inbound_manifests m ON m.manifest_id = l.manifest_id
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


def _target_bin(db, *, warehouse_id: int, bin_id: int):
    return db.execute(
        text(
            "SELECT\n"
            + _BIN_COLUMNS
            + "  FROM bins b\n"
            "  JOIN zones z ON z.zone_id = b.zone_id\n"
            " WHERE b.bin_id = :bin_id\n"
            "   AND b.warehouse_id = :warehouse_id\n"
        ),
        {"bin_id": bin_id, "warehouse_id": warehouse_id},
    ).fetchone()


def move_ticket(
    db,
    *,
    warehouse_id: int,
    ticket_id: str,
    bin_id: int,
    reason: str,
    moved_by: str,
    temporary: bool | None = None,
) -> dict[str, Any]:
    """Relocate one ticket to another active bin of the same warehouse.

    ``temporary`` is tri-state (B44 / D-28): ``None`` leaves the temporary
    marker exactly as it was, ``True`` stamps ``temporary_since``/``reason``,
    ``False`` clears both. Only the location and the marker change: quantities,
    ticket status and the stock ledger are untouched.
    """

    ticket = _locked_ticket(
        db, warehouse_id=warehouse_id, ticket_id=ticket_id
    )
    if ticket is None:
        raise TicketNotFoundError("票货不存在")

    if ticket.status not in MOVE_ALLOWED_STATUSES:
        raise TicketMoveNotAllowedError(
            "当前票货状态不允许改派",
            {
                "ticket_id": str(ticket.ticket_id),
                "status": ticket.status,
                "allowed_statuses": list(MOVE_ALLOWED_STATUSES),
            },
        )

    target = _target_bin(db, warehouse_id=warehouse_id, bin_id=bin_id)
    if target is None:
        raise BinNotFoundError(
            "目标库位不存在或不属于当前仓库",
            {"warehouse_id": warehouse_id, "bin_id": bin_id},
        )
    if not target.is_active:
        raise BinInactiveError(
            "目标库位已停用",
            {"bin_id": target.bin_id, "bin_code": target.bin_code},
        )

    to_location_path = _location_path(target.zone_code, target.bin_code)
    if target.bin_id == ticket.assigned_bin_id:
        raise TicketMoveNoopError(
            "票货已在目标库位",
            {
                "ticket_id": str(ticket.ticket_id),
                "bin_id": target.bin_id,
                "location_path": to_location_path,
            },
        )

    marker_set = ""
    params: dict[str, Any] = {
        "bin_id": target.bin_id,
        "location_path": to_location_path,
        "ticket_id": ticket_id,
    }
    if temporary is True:
        marker_set = (
            ",\n               temporary_since = NOW(),"
            "\n               temporary_reason = :temporary_reason"
        )
        params["temporary_reason"] = reason
    elif temporary is False:
        marker_set = (
            ",\n               temporary_since = NULL,"
            "\n               temporary_reason = NULL"
        )

    db.execute(
        text(
            """
            UPDATE shipyard_cargo_tickets
               SET assigned_bin_id = :bin_id,
                   location_path_snapshot = :location_path,
                   updated_at = NOW()"""
            + marker_set
            + """
             WHERE ticket_id = :ticket_id
            """
        ),
        params,
    )
    move = db.execute(
        text(
            """
            INSERT INTO shipyard_ticket_moves
                (warehouse_id, ticket_id, from_bin_id, to_bin_id,
                 from_location_path, to_location_path, reason, moved_by)
            VALUES
                (:warehouse_id, :ticket_id, :from_bin_id, :to_bin_id,
                 :from_location_path, :to_location_path, :reason, :moved_by)
            RETURNING move_id, warehouse_id, ticket_id,
                      from_bin_id, to_bin_id,
                      from_location_path, to_location_path,
                      reason, moved_by, moved_at
            """
        ),
        {
            "warehouse_id": warehouse_id,
            "ticket_id": ticket_id,
            "from_bin_id": ticket.assigned_bin_id,
            "to_bin_id": target.bin_id,
            "from_location_path": ticket.location_path_snapshot,
            "to_location_path": to_location_path,
            "reason": reason,
            "moved_by": moved_by,
        },
    ).fetchone()

    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_TICKET_MOVED,
        entity_type="shipyard_cargo_ticket",
        entity_id=0,
        user_id=moved_by,
        warehouse_id=warehouse_id,
        details={
            "move_id": str(move.move_id),
            "ticket_id": str(ticket.ticket_id),
            "ticket_no": ticket.ticket_no,
            "from_bin_id": move.from_bin_id,
            "from_location_path": move.from_location_path,
            "to_bin_id": move.to_bin_id,
            "to_location_path": move.to_location_path,
            "reason": move.reason,
            "ticket_status": ticket.status,
        },
    )
    db.commit()

    payload = get_ticket(
        db, warehouse_id=warehouse_id, ticket_id=ticket_id
    )
    if payload is None:  # pragma: no cover - defensive, row was just updated
        raise TicketNotFoundError("票货不存在")
    return {"ticket": payload, "move": _move_payload(move)}


def list_moves(
    db,
    *,
    warehouse_id: int,
    ticket_id: str,
) -> dict[str, Any]:
    """Move history of one ticket, newest first."""

    exists = db.execute(
        text(
            """
            SELECT 1
              FROM shipyard_cargo_tickets t
              JOIN shipyard_inbound_lines l ON l.line_id = t.inbound_line_id
              JOIN shipyard_inbound_manifests m ON m.manifest_id = l.manifest_id
             WHERE t.ticket_id = :ticket_id
               AND m.warehouse_id = :warehouse_id
               AND m.status <> :void_status
            """
        ),
        {
            "ticket_id": ticket_id,
            "warehouse_id": warehouse_id,
            "void_status": SHIPYARD_MANIFEST_VOID,
        },
    ).fetchone()
    if exists is None:
        raise TicketNotFoundError("票货不存在")

    rows = db.execute(
        text(
            _MOVE_SELECT
            + " WHERE m.ticket_id = :ticket_id"
            "   AND m.warehouse_id = :warehouse_id"
            " ORDER BY m.moved_at DESC, m.move_id DESC"
        ),
        {"ticket_id": ticket_id, "warehouse_id": warehouse_id},
    ).fetchall()
    return {"moves": [_move_payload(row) for row in rows]}
