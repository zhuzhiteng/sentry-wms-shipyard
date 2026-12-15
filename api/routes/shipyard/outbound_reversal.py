"""Outbound reversal endpoints (出库撤销, B26).

Four endpoints on the shipyard blueprint:

* reverse one outbound task (whole ticket),
* list the reversal tickets of a warehouse,
* resolve an active reversal by restocking the ticket,
* resolve an active reversal by returning the cargo to the customer.
"""

from __future__ import annotations

from flask import g, jsonify, request

from middleware.auth_middleware import (
    check_warehouse_access,
    require_admin_or_page_permission,
    require_auth,
)
from middleware.db import with_db
from schemas.shipyard import (
    ResolveOutboundReversalRequest,
    ReverseOutboundTaskRequest,
)
from services.shipyard.outbound_reversal_service import (
    REVERSAL_STATUSES,
    get_outbound_reversal,
    list_outbound_reversals,
    restock_outbound_reversal,
    return_outbound_reversal,
    reverse_outbound_task,
)
from services.shipyard.outbound_turnover_service import (
    get_outbound_task_context,
)
from utils.validation import validate_body

from . import require_shipyard_roles, shipyard_bp

OUTBOUND_PAGE = "shipyard-outbound"
OUTBOUND_REVERSAL_ROLES = ("SHIPYARD_MANAGER",)


def _invalid(code: str, message: str | None = None):
    body = {"error": code}
    if message:
        body["message"] = message
    return jsonify(body), 400


@shipyard_bp.post("/outbound/tasks/<uuid:task_id>/reverse")
@require_auth
@require_shipyard_roles(*OUTBOUND_REVERSAL_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@validate_body(ReverseOutboundTaskRequest)
@with_db
def reverse_shipyard_outbound_task(task_id, validated):
    # The warehouse comes from the task itself, so a caller cannot reverse a
    # task of a warehouse it has no access to.
    context = get_outbound_task_context(g.db, str(task_id))
    ok, denied = check_warehouse_access(context.warehouse_id)
    if not ok:
        return denied
    return jsonify(
        reverse_outbound_task(
            g.db,
            task_id=str(task_id),
            reason=validated.reason,
            reversed_by=g.current_user["username"],
        )
    )


@shipyard_bp.get("/outbound/reversals")
@require_auth
@require_admin_or_page_permission(OUTBOUND_PAGE)
@with_db
def get_shipyard_outbound_reversals():
    try:
        warehouse_id = int(request.args.get("warehouse_id", ""))
        limit = int(request.args.get("limit", "50"))
        offset = int(request.args.get("offset", "0"))
    except (TypeError, ValueError):
        return _invalid(
            "invalid_query",
            "warehouse_id, limit and offset must be integers",
        )
    if limit < 1 or limit > 200 or offset < 0:
        return _invalid(
            "invalid_query",
            "limit must be 1-200 and offset must not be negative",
        )
    status = (request.args.get("status") or "").strip().upper() or None
    if status is not None and status not in REVERSAL_STATUSES:
        return _invalid(
            "invalid_status",
            "status must be ACTIVE, RESTOCKED or RETURNED",
        )
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        list_outbound_reversals(
            g.db,
            warehouse_id=warehouse_id,
            status=status,
            limit=limit,
            offset=offset,
        )
    )


@shipyard_bp.post("/outbound/reversals/<uuid:reversal_id>/restock")
@require_auth
@require_shipyard_roles(*OUTBOUND_REVERSAL_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@validate_body(ResolveOutboundReversalRequest)
@with_db
def restock_shipyard_outbound_reversal(reversal_id, validated):
    current = get_outbound_reversal(g.db, str(reversal_id))
    ok, denied = check_warehouse_access(current["warehouse_id"])
    if not ok:
        return denied
    return jsonify(
        restock_outbound_reversal(
            g.db,
            reversal_id=str(reversal_id),
            note=validated.note,
            resolved_by=g.current_user["username"],
        )
    )


@shipyard_bp.post("/outbound/reversals/<uuid:reversal_id>/return")
@require_auth
@require_shipyard_roles(*OUTBOUND_REVERSAL_ROLES)
@require_admin_or_page_permission(OUTBOUND_PAGE)
@validate_body(ResolveOutboundReversalRequest)
@with_db
def return_shipyard_outbound_reversal(reversal_id, validated):
    current = get_outbound_reversal(g.db, str(reversal_id))
    ok, denied = check_warehouse_access(current["warehouse_id"])
    if not ok:
        return denied
    return jsonify(
        return_outbound_reversal(
            g.db,
            reversal_id=str(reversal_id),
            note=validated.note,
            resolved_by=g.current_user["username"],
        )
    )
