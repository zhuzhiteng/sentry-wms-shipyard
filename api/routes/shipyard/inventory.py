"""Read-only shipyard inventory endpoints, bin relocation (B24) and manual
ticket splitting (B68 / D-44)."""

from __future__ import annotations

from flask import g, jsonify, request

from middleware.auth_middleware import (
    check_warehouse_access,
    require_admin_or_page_permission,
    require_auth,
)
from middleware.db import with_db
from schemas.shipyard import ManualTicketSplitRequest, TicketMoveRequest
from services.shipyard.inventory_query_service import (
    TICKET_STATUSES,
    get_ticket,
    list_tickets,
    summarize_inventory,
)
from services.shipyard.receipt_service import get_ticket_context
from services.shipyard.ticket_move_service import (
    list_bins,
    list_moves,
    move_ticket,
)
from services.shipyard.ticket_split_service import split_ticket_manually
from utils.validation import validate_body

from . import require_shipyard_roles, shipyard_bp

_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200

INVENTORY_EDIT_ROLES = ("SHIPYARD_MANAGER",)

_TRUE_FLAGS = frozenset({"true", "1", "yes"})
_FALSE_FLAGS = frozenset({"false", "0", "no", ""})


def _invalid(code: str):
    return jsonify({"error": code}), 400


def _warehouse_id() -> int | None:
    try:
        return int(request.args.get("warehouse_id", ""))
    except (TypeError, ValueError):
        return None


def _optional_int(name: str, code: str) -> tuple[int | None, tuple | None]:
    raw = (request.args.get(name) or "").strip()
    if not raw:
        return None, None
    try:
        return int(raw), None
    except (TypeError, ValueError):
        return None, _invalid(code)


def _temporary_flag() -> tuple[bool | None, tuple | None]:
    """Parse the optional ``temporary`` filter (B44 / D-28).

    Absent or blank means "do not filter" -- that is different from
    ``temporary=false`` (only unmarked tickets).
    """

    raw = (request.args.get("temporary") or "").strip().lower()
    if not raw:
        return None, None
    if raw in _TRUE_FLAGS:
        return True, None
    if raw in _FALSE_FLAGS:
        return False, None
    return None, _invalid("invalid_temporary")


@shipyard_bp.get("/inventory/tickets")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_inventory_tickets():
    warehouse_id = _warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied

    try:
        limit = int(request.args.get("limit", str(_DEFAULT_LIMIT)))
    except (TypeError, ValueError):
        return _invalid("invalid_limit")
    if limit < 1 or limit > _MAX_LIMIT:
        return _invalid("invalid_limit")

    try:
        offset = int(request.args.get("offset", "0"))
    except (TypeError, ValueError):
        return _invalid("invalid_offset")
    if offset < 0:
        return _invalid("invalid_offset")

    status = (request.args.get("status") or "").strip().upper() or None
    if status is not None and status not in TICKET_STATUSES:
        return _invalid("invalid_status")

    zone_id, error = _optional_int("zone_id", "invalid_zone_id")
    if error is not None:
        return error
    bin_id, error = _optional_int("bin_id", "invalid_bin_id")
    if error is not None:
        return error

    temporary, error = _temporary_flag()
    if error is not None:
        return error

    q = (request.args.get("q") or "").strip() or None
    ship_no = (request.args.get("ship_no") or "").strip() or None

    return jsonify(
        list_tickets(
            g.db,
            warehouse_id=warehouse_id,
            q=q,
            ship_no=ship_no,
            status=status,
            zone_id=zone_id,
            bin_id=bin_id,
            temporary=temporary,
            limit=limit,
            offset=offset,
        )
    )


@shipyard_bp.get("/inventory/tickets/<uuid:ticket_id>")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_inventory_ticket(ticket_id):
    warehouse_id = _warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied

    payload = get_ticket(
        g.db, warehouse_id=warehouse_id, ticket_id=str(ticket_id)
    )
    if payload is None:
        return jsonify({"error": "ticket_not_found"}), 404
    return jsonify(payload)


@shipyard_bp.get("/inventory/summary")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_inventory_summary():
    warehouse_id = _warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(summarize_inventory(g.db, warehouse_id=warehouse_id))


@shipyard_bp.get("/inventory/bins")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_inventory_bins():
    warehouse_id = _warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied

    raw = (request.args.get("include_inactive") or "").strip().lower()
    if raw not in _TRUE_FLAGS and raw not in _FALSE_FLAGS:
        return _invalid("invalid_include_inactive")
    return jsonify(
        list_bins(
            g.db,
            warehouse_id=warehouse_id,
            include_inactive=raw in _TRUE_FLAGS,
        )
    )


@shipyard_bp.get("/inventory/tickets/<uuid:ticket_id>/moves")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_inventory_ticket_moves(ticket_id):
    warehouse_id = _warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        list_moves(
            g.db,
            warehouse_id=warehouse_id,
            ticket_id=str(ticket_id),
        )
    )


@shipyard_bp.post("/inventory/tickets/<uuid:ticket_id>/move")
@require_auth
@require_shipyard_roles(*INVENTORY_EDIT_ROLES)
@require_admin_or_page_permission("inventory")
@validate_body(TicketMoveRequest)
@with_db
def move_inventory_ticket(ticket_id, validated):
    # The warehouse comes from the ticket, so the body cannot address another
    # warehouse's bin; access is checked against the ticket's own warehouse.
    context = get_ticket_context(g.db, str(ticket_id))
    ok, denied = check_warehouse_access(context.warehouse_id)
    if not ok:
        return denied
    payload = move_ticket(
        g.db,
        warehouse_id=context.warehouse_id,
        ticket_id=str(ticket_id),
        bin_id=validated.bin_id,
        reason=validated.reason,
        moved_by=g.current_user["username"],
        temporary=validated.temporary,
    )
    return jsonify(payload)


@shipyard_bp.post("/inbound/tickets/<uuid:ticket_id>/split")
@require_auth
@require_shipyard_roles(*INVENTORY_EDIT_ROLES)
@require_admin_or_page_permission("inventory")
@validate_body(ManualTicketSplitRequest)
@with_db
def split_inbound_ticket(ticket_id, validated):
    # The warehouse comes from the ticket itself; the caller cannot name
    # another warehouse in the body.
    context = get_ticket_context(g.db, str(ticket_id))
    ok, denied = check_warehouse_access(context.warehouse_id)
    if not ok:
        return denied
    payload = split_ticket_manually(
        g.db,
        warehouse_id=context.warehouse_id,
        ticket_id=str(ticket_id),
        tag_suffixes=validated.tag_suffixes,
        reason=validated.reason,
        split_by=g.current_user["username"],
    )
    return jsonify(payload)
