"""Shipyard cycle count endpoints (盘点, B28).

Seven endpoints, all behind ``SHIPYARD_MANAGER`` (ADMIN bypasses the role
check) plus the ``inventory`` page key, and all scoped to a warehouse: the
create body carries ``warehouse_id``, every other call passes it as a query
parameter so a count of another warehouse answers 404, not 403.
"""

from __future__ import annotations

from flask import g, jsonify, request

from middleware.auth_middleware import (
    check_warehouse_access,
    require_admin_or_page_permission,
    require_auth,
)
from middleware.db import with_db
from schemas.shipyard import CreateCountSessionRequest, UpdateCountLinesRequest
from services.shipyard.count_service import (
    COUNT_STATUSES,
    approve_count,
    cancel_count,
    create_count,
    get_count,
    list_counts,
    submit_count,
    update_count_lines,
)
from utils.validation import validate_body

from . import require_shipyard_roles, shipyard_bp

_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200

COUNT_ROLES = ("SHIPYARD_MANAGER",)


def _invalid(code: str, **details):
    body = {"error": code}
    body.update(details)
    return jsonify(body), 400


def _query_warehouse_id() -> int | None:
    try:
        return int(request.args.get("warehouse_id", ""))
    except (TypeError, ValueError):
        return None


def _paging() -> tuple[int, int] | tuple[None, tuple]:
    try:
        limit = int(request.args.get("limit", str(_DEFAULT_LIMIT)))
    except (TypeError, ValueError):
        return None, _invalid("invalid_limit")
    if limit < 1 or limit > _MAX_LIMIT:
        return None, _invalid("invalid_limit")

    try:
        offset = int(request.args.get("offset", "0"))
    except (TypeError, ValueError):
        return None, _invalid("invalid_offset")
    if offset < 0:
        return None, _invalid("invalid_offset")
    return (limit, offset), None


@shipyard_bp.post("/inventory/counts")
@require_auth
@require_shipyard_roles(*COUNT_ROLES)
@require_admin_or_page_permission("inventory")
@validate_body(CreateCountSessionRequest)
@with_db
def create_inventory_count(validated):
    ok, denied = check_warehouse_access(validated.warehouse_id)
    if not ok:
        return denied
    payload = create_count(
        g.db,
        warehouse_id=validated.warehouse_id,
        zone_id=validated.zone_id,
        note=validated.note,
        created_by=g.current_user["username"],
    )
    return jsonify(payload), 201


@shipyard_bp.get("/inventory/counts")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def list_inventory_counts():
    warehouse_id = _query_warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied

    paging, error = _paging()
    if error is not None:
        return error
    limit, offset = paging

    status = (request.args.get("status") or "").strip().upper() or None
    if status is not None and status not in COUNT_STATUSES:
        return _invalid("invalid_status")

    return jsonify(
        list_counts(
            g.db,
            warehouse_id=warehouse_id,
            status=status,
            limit=limit,
            offset=offset,
        )
    )


@shipyard_bp.get("/inventory/counts/<uuid:count_id>")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_inventory_count(count_id):
    warehouse_id = _query_warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(get_count(g.db, warehouse_id=warehouse_id, count_id=str(count_id)))


@shipyard_bp.put("/inventory/counts/<uuid:count_id>/lines")
@require_auth
@require_shipyard_roles(*COUNT_ROLES)
@require_admin_or_page_permission("inventory")
@validate_body(UpdateCountLinesRequest)
@with_db
def update_inventory_count_lines(count_id, validated):
    warehouse_id = _query_warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        update_count_lines(
            g.db,
            warehouse_id=warehouse_id,
            count_id=str(count_id),
            lines=validated.lines,
        )
    )


@shipyard_bp.post("/inventory/counts/<uuid:count_id>/submit")
@require_auth
@require_shipyard_roles(*COUNT_ROLES)
@require_admin_or_page_permission("inventory")
@with_db
def submit_inventory_count(count_id):
    warehouse_id = _query_warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        submit_count(
            g.db,
            warehouse_id=warehouse_id,
            count_id=str(count_id),
            submitted_by=g.current_user["username"],
        )
    )


@shipyard_bp.post("/inventory/counts/<uuid:count_id>/approve")
@require_auth
@require_shipyard_roles(*COUNT_ROLES)
@require_admin_or_page_permission("inventory")
@with_db
def approve_inventory_count(count_id):
    warehouse_id = _query_warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        approve_count(
            g.db,
            warehouse_id=warehouse_id,
            count_id=str(count_id),
            approved_by=g.current_user["username"],
        )
    )


@shipyard_bp.post("/inventory/counts/<uuid:count_id>/cancel")
@require_auth
@require_shipyard_roles(*COUNT_ROLES)
@require_admin_or_page_permission("inventory")
@with_db
def cancel_inventory_count(count_id):
    warehouse_id = _query_warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        cancel_count(
            g.db,
            warehouse_id=warehouse_id,
            count_id=str(count_id),
            cancelled_by=g.current_user["username"],
        )
    )
