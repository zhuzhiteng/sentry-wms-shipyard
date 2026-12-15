"""Shipyard receipt exception endpoints (收货差异单, B30 / D-19).

Four endpoints: list, detail, close and the one-off backfill. Creation is
automatic -- the acceptance-sheet and ticket-receipt routes call the service --
so there is no "create exception" endpoint. Every call is scoped to a warehouse
carried in the query string (or the backfill body); an exception of another
warehouse answers 404, not 403.
"""

from __future__ import annotations

import uuid

from flask import g, jsonify, request

from middleware.auth_middleware import (
    check_warehouse_access,
    require_admin_or_page_permission,
    require_auth,
)
from middleware.db import with_db
from schemas.shipyard import (
    BackfillReceiptExceptionsRequest,
    CloseReceiptExceptionRequest,
    UpdateReceiptExceptionLineRequest,
)
from services.shipyard.receipt_exception_service import (
    EXCEPTION_STATUSES,
    backfill,
    close_exception,
    get_exception,
    list_exceptions,
    update_exception_line,
)
from utils.validation import validate_body

from . import require_shipyard_roles, shipyard_bp
from .receipts import RECEIPT_WRITE_ROLES

_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200

EXCEPTION_WRITE_ROLES = ("SHIPYARD_MANAGER",)
# D-37: the quality verdict is entered on the acceptance screen, i.e. by the
# same people who receive the cargo (the closing decision stays manager-only).
EXCEPTION_LINE_EDIT_ROLES = RECEIPT_WRITE_ROLES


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


@shipyard_bp.get("/inbound/receipt-exceptions")
@require_auth
@require_admin_or_page_permission("inbound")
@with_db
def list_inbound_receipt_exceptions():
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
    if status is not None and status not in EXCEPTION_STATUSES:
        return _invalid("invalid_status")

    raw_manifest_id = (request.args.get("manifest_id") or "").strip()
    manifest_id = None
    if raw_manifest_id:
        try:
            manifest_id = str(uuid.UUID(raw_manifest_id))
        except ValueError:
            return _invalid("invalid_manifest_id")

    return jsonify(
        list_exceptions(
            g.db,
            warehouse_id=warehouse_id,
            status=status,
            manifest_id=manifest_id,
            limit=limit,
            offset=offset,
        )
    )


@shipyard_bp.get("/inbound/receipt-exceptions/<uuid:exception_id>")
@require_auth
@require_admin_or_page_permission("inbound")
@with_db
def get_inbound_receipt_exception(exception_id):
    warehouse_id = _query_warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        get_exception(
            g.db,
            warehouse_id=warehouse_id,
            exception_id=str(exception_id),
        )
    )


@shipyard_bp.post("/inbound/receipt-exceptions/<uuid:exception_id>/close")
@require_auth
@require_shipyard_roles(*EXCEPTION_WRITE_ROLES)
@require_admin_or_page_permission("inbound")
@validate_body(CloseReceiptExceptionRequest)
@with_db
def close_inbound_receipt_exception(exception_id, validated):
    warehouse_id = _query_warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        close_exception(
            g.db,
            warehouse_id=warehouse_id,
            exception_id=str(exception_id),
            resolution=validated.resolution,
            note=validated.note,
            closed_by=g.current_user["username"],
        )
    )


@shipyard_bp.patch(
    "/inbound/receipt-exceptions/<uuid:exception_id>/lines/<uuid:line_id>"
)
@require_auth
@require_shipyard_roles(*EXCEPTION_LINE_EDIT_ROLES)
@require_admin_or_page_permission("inbound")
@validate_body(UpdateReceiptExceptionLineRequest)
@with_db
def update_inbound_receipt_exception_line(exception_id, line_id, validated):
    warehouse_id = _query_warehouse_id()
    if warehouse_id is None:
        return _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return denied
    return jsonify(
        update_exception_line(
            g.db,
            warehouse_id=warehouse_id,
            exception_id=str(exception_id),
            line_id=str(line_id),
            accepted_quantity=validated.accepted_quantity,
            rejected_quantity=validated.rejected_quantity,
            rejected_reason=validated.rejected_reason,
            actor=g.current_user["username"],
        )
    )


@shipyard_bp.post("/inbound/receipt-exceptions/backfill")
@require_auth
@require_shipyard_roles(*EXCEPTION_WRITE_ROLES)
@require_admin_or_page_permission("inbound")
@validate_body(BackfillReceiptExceptionsRequest)
@with_db
def backfill_inbound_receipt_exceptions(validated):
    ok, denied = check_warehouse_access(validated.warehouse_id)
    if not ok:
        return denied
    return jsonify(
        backfill(
            g.db,
            warehouse_id=validated.warehouse_id,
            actor=g.current_user["username"],
        )
    )
