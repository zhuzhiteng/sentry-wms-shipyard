"""Read-only shipyard inventory queries: cargo tickets and the zone board.

Every function here only issues SELECT statements. Warehouse scope is derived
from the inbound manifest the ticket came from, because cargo tickets carry no
warehouse column of their own.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import text

from constants import (
    SHIPYARD_MANIFEST_VOID,
    SHIPYARD_SHORTAGE_NONE,
    SHIPYARD_TICKET_EXPECTED,
    SHIPYARD_TICKET_PARTIAL,
    SHIPYARD_TICKET_QUARANTINED,
)

TICKET_STATUSES = (
    SHIPYARD_TICKET_EXPECTED,
    SHIPYARD_TICKET_PARTIAL,
    "IN_STOCK",
    "ALLOCATED",
    "OUTBOUND",
    "CANCELLED",
    "EXCEPTION",
    # D-38: the quarantine list is the normal ticket list filtered by status.
    SHIPYARD_TICKET_QUARANTINED,
)

_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200

_TICKET_SELECT = """
SELECT t.ticket_id,
       t.ticket_no,
       l.ship_no,
       l.engineering_no,
       l.production_drawing_no,
       l.manufacturer_name,
       l.material_code,
       l.item_name,
       l.item_spec,
       t.declared_quantity,
       t.received_quantity,
       t.on_hand_quantity,
       GREATEST(t.declared_quantity - t.received_quantity, 0) AS shortage_quantity,
       t.expected_pallet_count,
       t.status,
       t.shortage_status,
       z.zone_id,
       z.zone_code,
       z.zone_name,
       z.zone_type,
       b.bin_id,
       b.bin_code,
       t.location_path_snapshot,
       t.temporary_since,
       t.temporary_reason,
       t.quarantined_at,
       t.quarantine_reason,
       t.created_at,
       (SELECT COUNT(*)::int
          FROM shipyard_pallet_units p
         WHERE p.ticket_id = t.ticket_id) AS pallet_count,
       ARRAY(
           SELECT p.tag_suffix
             FROM shipyard_pallet_units p
            WHERE p.ticket_id = t.ticket_id
              AND p.tag_suffix IS NOT NULL
            ORDER BY p.tag_suffix
       ) AS tag_suffixes,
       ARRAY(
           SELECT DISTINCT p.batch_no
             FROM shipyard_pallet_units p
            WHERE p.ticket_id = t.ticket_id
              AND p.batch_no IS NOT NULL
            ORDER BY p.batch_no
       ) AS batch_nos
  FROM shipyard_cargo_tickets t
  JOIN shipyard_inbound_lines l ON l.line_id = t.inbound_line_id
  JOIN shipyard_inbound_manifests m ON m.manifest_id = l.manifest_id
  JOIN bins b ON b.bin_id = t.assigned_bin_id
  JOIN zones z ON z.zone_id = b.zone_id
"""

_PALLET_SELECT = """
SELECT pallet_id, tag_suffix, batch_no, factory_pallet_no,
       installation_pallet_no, status, received_at
  FROM shipyard_pallet_units
 WHERE ticket_id = :ticket_id
 ORDER BY tag_suffix NULLS LAST, created_at, pallet_id
"""

_SUMMARY_SQL = """
WITH scoped AS (
    SELECT t.ticket_id,
           t.status,
           t.declared_quantity,
           t.received_quantity,
           t.on_hand_quantity,
           t.shortage_status,
           t.assigned_bin_id,
           l.ship_no,
           (SELECT COUNT(*)::int
              FROM shipyard_pallet_units p
             WHERE p.ticket_id = t.ticket_id) AS pallet_count
      FROM shipyard_cargo_tickets t
      JOIN shipyard_inbound_lines l ON l.line_id = t.inbound_line_id
      JOIN shipyard_inbound_manifests m ON m.manifest_id = l.manifest_id
     WHERE m.warehouse_id = :warehouse_id
       AND m.status <> :void_status
)
SELECT z.zone_id,
       z.zone_code,
       z.zone_name,
       COUNT(*)::int AS ticket_count,
       COALESCE(SUM(s.pallet_count), 0)::int AS pallet_count,
       COALESCE(SUM(s.on_hand_quantity), 0) AS on_hand_quantity,
       COALESCE(SUM(
           CASE
               WHEN s.status IN (:expected_status, :partial_status)
               THEN GREATEST(s.declared_quantity - s.received_quantity, 0)
               ELSE 0
           END
       ), 0) AS pending_quantity,
       COUNT(*) FILTER (
           WHERE s.shortage_status <> :none_status
       )::int AS shortage_ticket_count,
       array_agg(DISTINCT s.ship_no ORDER BY s.ship_no) AS ship_nos
  FROM scoped s
  JOIN bins b ON b.bin_id = s.assigned_bin_id
  JOIN zones z ON z.zone_id = b.zone_id
 GROUP BY z.zone_id, z.zone_code, z.zone_name
 ORDER BY z.zone_code, z.zone_id
"""

_AS_OF_SQL = "SELECT CURRENT_DATE::text AS as_of"


def _decimal_text(value: Any) -> str:
    if value is None:
        return "0.000"
    return format(Decimal(str(value)), ".3f")


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _like_pattern(value: str) -> str:
    """Wrap a user term in %...% and neutralise ILIKE wildcards.

    ``!`` is used as the escape character so the pattern never depends on
    PostgreSQL's backslash settings.
    """

    escaped = value.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


def _ticket_filters(
    *,
    warehouse_id: int,
    q: str | None,
    ship_no: str | None,
    status: str | None,
    zone_id: int | None,
    bin_id: int | None,
    temporary: bool | None = None,
) -> tuple[str, dict[str, Any]]:
    clauses = ["m.warehouse_id = :warehouse_id", "m.status <> :void_status"]
    params: dict[str, Any] = {
        "warehouse_id": warehouse_id,
        "void_status": SHIPYARD_MANIFEST_VOID,
    }
    if q:
        clauses.append(
            """(
                t.ticket_no ILIKE :q ESCAPE '!'
                OR l.ship_no ILIKE :q ESCAPE '!'
                OR l.engineering_no ILIKE :q ESCAPE '!'
                OR l.production_drawing_no ILIKE :q ESCAPE '!'
                OR l.material_code ILIKE :q ESCAPE '!'
                OR l.item_name ILIKE :q ESCAPE '!'
                OR b.bin_code ILIKE :q ESCAPE '!'
                OR EXISTS (
                    SELECT 1
                      FROM shipyard_pallet_units p
                     WHERE p.ticket_id = t.ticket_id
                       AND (
                           p.tag_suffix ILIKE :q ESCAPE '!'
                           OR p.batch_no ILIKE :q ESCAPE '!'
                           OR p.factory_pallet_no ILIKE :q ESCAPE '!'
                       )
                )
            )"""
        )
        params["q"] = _like_pattern(q)
    if ship_no:
        clauses.append("l.ship_no = :ship_no")
        params["ship_no"] = ship_no
    if status:
        clauses.append("t.status = :status")
        params["status"] = status
    if zone_id is not None:
        clauses.append("b.zone_id = :zone_id")
        params["zone_id"] = zone_id
    if bin_id is not None:
        clauses.append("t.assigned_bin_id = :bin_id")
        params["bin_id"] = bin_id
    if temporary is True:
        clauses.append("t.temporary_since IS NOT NULL")
    elif temporary is False:
        clauses.append("t.temporary_since IS NULL")
    return " AND ".join(clauses), params


def _ticket_payload(row) -> dict[str, Any]:
    return {
        "ticket_id": str(row.ticket_id),
        "ticket_no": row.ticket_no,
        "ship_no": row.ship_no,
        "engineering_no": row.engineering_no,
        "production_drawing_no": row.production_drawing_no,
        "manufacturer_name": row.manufacturer_name,
        "material_code": row.material_code,
        "item_name": row.item_name,
        "item_spec": row.item_spec,
        "batch_nos": list(row.batch_nos or []),
        "declared_quantity": _decimal_text(row.declared_quantity),
        "received_quantity": _decimal_text(row.received_quantity),
        "on_hand_quantity": _decimal_text(row.on_hand_quantity),
        "shortage_quantity": _decimal_text(row.shortage_quantity),
        "expected_pallet_count": row.expected_pallet_count,
        "pallet_count": int(row.pallet_count or 0),
        "tag_suffixes": list(row.tag_suffixes or []),
        "status": row.status,
        "shortage_status": row.shortage_status,
        "zone_id": row.zone_id,
        "zone_code": row.zone_code,
        "zone_name": row.zone_name,
        "zone_type": row.zone_type,
        "bin_id": row.bin_id,
        "bin_code": row.bin_code,
        "location_path": row.location_path_snapshot,
        "temporary_since": _iso(row.temporary_since),
        "temporary_reason": row.temporary_reason,
        "quarantined_at": _iso(row.quarantined_at),
        "quarantine_reason": row.quarantine_reason,
        "created_at": _iso(row.created_at),
    }


def list_tickets(
    db,
    *,
    warehouse_id: int,
    q: str | None = None,
    ship_no: str | None = None,
    status: str | None = None,
    zone_id: int | None = None,
    bin_id: int | None = None,
    temporary: bool | None = None,
    limit: int = _DEFAULT_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    where_sql, params = _ticket_filters(
        warehouse_id=warehouse_id,
        q=q,
        ship_no=ship_no,
        status=status,
        zone_id=zone_id,
        bin_id=bin_id,
        temporary=temporary,
    )
    total = db.execute(
        text(
            "SELECT COUNT(*)::int AS total"
            "  FROM shipyard_cargo_tickets t"
            "  JOIN shipyard_inbound_lines l ON l.line_id = t.inbound_line_id"
            "  JOIN shipyard_inbound_manifests m ON m.manifest_id = l.manifest_id"
            "  JOIN bins b ON b.bin_id = t.assigned_bin_id"
            "  JOIN zones z ON z.zone_id = b.zone_id"
            " WHERE "
            + where_sql
        ),
        params,
    ).scalar_one()
    rows = db.execute(
        text(
            _TICKET_SELECT
            + " WHERE "
            + where_sql
            + " ORDER BY t.created_at DESC, t.ticket_no"
            " LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": limit, "offset": offset},
    ).fetchall()
    return {
        "items": [_ticket_payload(row) for row in rows],
        "total": int(total),
        "limit": limit,
        "offset": offset,
    }


def get_ticket(
    db,
    *,
    warehouse_id: int,
    ticket_id: str,
) -> dict[str, Any] | None:
    row = db.execute(
        text(
            _TICKET_SELECT
            + " WHERE m.warehouse_id = :warehouse_id"
            "   AND m.status <> :void_status"
            "   AND t.ticket_id = :ticket_id"
        ),
        {
            "warehouse_id": warehouse_id,
            "void_status": SHIPYARD_MANIFEST_VOID,
            "ticket_id": ticket_id,
        },
    ).fetchone()
    if row is None:
        return None
    pallets = db.execute(
        text(_PALLET_SELECT), {"ticket_id": ticket_id}
    ).fetchall()
    payload = _ticket_payload(row)
    payload["pallets"] = [
        {
            "pallet_id": str(pallet.pallet_id),
            "tag_suffix": pallet.tag_suffix,
            "batch_no": pallet.batch_no,
            "factory_pallet_no": pallet.factory_pallet_no,
            "installation_pallet_no": pallet.installation_pallet_no,
            "status": pallet.status,
            "received_at": _iso(pallet.received_at),
        }
        for pallet in pallets
    ]
    return payload


def summarize_inventory(db, *, warehouse_id: int) -> dict[str, Any]:
    rows = db.execute(
        text(_SUMMARY_SQL),
        {
            "warehouse_id": warehouse_id,
            "void_status": SHIPYARD_MANIFEST_VOID,
            "expected_status": SHIPYARD_TICKET_EXPECTED,
            "partial_status": SHIPYARD_TICKET_PARTIAL,
            "none_status": SHIPYARD_SHORTAGE_NONE,
        },
    ).fetchall()
    as_of = db.execute(text(_AS_OF_SQL)).scalar_one()

    zones = []
    totals = {
        "ticket_count": 0,
        "pallet_count": 0,
        "on_hand_quantity": Decimal("0"),
        "pending_quantity": Decimal("0"),
        "shortage_ticket_count": 0,
        "ship_nos": set(),
    }
    for row in rows:
        ship_nos = sorted(row.ship_nos or [])
        zones.append(
            {
                "zone_id": row.zone_id,
                "zone_code": row.zone_code,
                "zone_name": row.zone_name,
                "ticket_count": int(row.ticket_count),
                "pallet_count": int(row.pallet_count),
                "on_hand_quantity": _decimal_text(row.on_hand_quantity),
                "pending_quantity": _decimal_text(row.pending_quantity),
                "shortage_ticket_count": int(row.shortage_ticket_count),
                "ship_nos": ship_nos,
            }
        )
        totals["ticket_count"] += int(row.ticket_count)
        totals["pallet_count"] += int(row.pallet_count)
        totals["on_hand_quantity"] += Decimal(str(row.on_hand_quantity))
        totals["pending_quantity"] += Decimal(str(row.pending_quantity))
        totals["shortage_ticket_count"] += int(row.shortage_ticket_count)
        totals["ship_nos"].update(ship_nos)

    return {
        "as_of": as_of,
        "zones": zones,
        "totals": {
            "ticket_count": totals["ticket_count"],
            "pallet_count": totals["pallet_count"],
            "on_hand_quantity": _decimal_text(totals["on_hand_quantity"]),
            "pending_quantity": _decimal_text(totals["pending_quantity"]),
            "shortage_ticket_count": totals["shortage_ticket_count"],
            "ship_nos": sorted(totals["ship_nos"]),
        },
    }
