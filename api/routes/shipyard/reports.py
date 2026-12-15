"""Shipyard read-only report endpoints (报表, D-22 / B34).

Seven GETs, all aggregated server side and all scoped to a warehouse given in
the query string. They reuse the existing ``inventory`` page key -- a report is
a read view of inventory, and D-22 adds no new key -- and never write.
"""

from __future__ import annotations

from flask import g, jsonify, request

from middleware.auth_middleware import (
    check_warehouse_access,
    require_admin_or_page_permission,
    require_auth,
)
from middleware.db import with_db
from services.shipyard.report_service import (
    count_accuracy,
    exception_aging,
    inventory_by_ship,
    outbound_summary,
    quality_report,
    receiving_summary,
    undelivered_report,
)

from . import shipyard_bp

_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200
_DEFAULT_DAYS = 30
_MAX_DAYS = 365


def _invalid(code: str):
    return jsonify({"error": code}), 400


def _warehouse_id() -> int | None:
    try:
        return int(request.args.get("warehouse_id", ""))
    except (TypeError, ValueError):
        return None


def _paging():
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


def _scoped_warehouse():
    """Return (warehouse_id, error_response); both reports and writes share it."""
    warehouse_id = _warehouse_id()
    if warehouse_id is None:
        return None, _invalid("invalid_warehouse_id")
    ok, denied = check_warehouse_access(warehouse_id)
    if not ok:
        return None, denied
    return warehouse_id, None


@shipyard_bp.get("/reports/receiving")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_report_receiving():
    warehouse_id, error = _scoped_warehouse()
    if error is not None:
        return error
    return jsonify(receiving_summary(g.db, warehouse_id=warehouse_id))


@shipyard_bp.get("/reports/undelivered")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_report_undelivered():
    warehouse_id, error = _scoped_warehouse()
    if error is not None:
        return error
    paging, error = _paging()
    if error is not None:
        return error
    limit, offset = paging
    return jsonify(
        undelivered_report(
            g.db, warehouse_id=warehouse_id, limit=limit, offset=offset
        )
    )


@shipyard_bp.get("/reports/outbound")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_report_outbound():
    warehouse_id, error = _scoped_warehouse()
    if error is not None:
        return error
    return jsonify(outbound_summary(g.db, warehouse_id=warehouse_id))


@shipyard_bp.get("/reports/by-ship")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_report_by_ship():
    warehouse_id, error = _scoped_warehouse()
    if error is not None:
        return error
    return jsonify(inventory_by_ship(g.db, warehouse_id=warehouse_id))


@shipyard_bp.get("/reports/exception-aging")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_report_exception_aging():
    warehouse_id, error = _scoped_warehouse()
    if error is not None:
        return error
    return jsonify(exception_aging(g.db, warehouse_id=warehouse_id))


@shipyard_bp.get("/reports/count-accuracy")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_report_count_accuracy():
    warehouse_id, error = _scoped_warehouse()
    if error is not None:
        return error
    try:
        days = int(request.args.get("days", str(_DEFAULT_DAYS)))
    except (TypeError, ValueError):
        return _invalid("invalid_days")
    if days < 1 or days > _MAX_DAYS:
        return _invalid("invalid_days")
    return jsonify(count_accuracy(g.db, warehouse_id=warehouse_id, days=days))


@shipyard_bp.get("/reports/quality")
@require_auth
@require_admin_or_page_permission("inventory")
@with_db
def get_report_quality():
    warehouse_id, error = _scoped_warehouse()
    if error is not None:
        return error
    return jsonify(quality_report(g.db, warehouse_id=warehouse_id))
