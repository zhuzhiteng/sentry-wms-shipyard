"""Quarantine endpoints (不合格隔离待检, B66 / D-37, D-38).

Two write endpoints on one ticket:

* ``POST /inbound/tickets/<id>/quarantine`` splits the rejected share into a new
  ``QUARANTINED`` ticket in the warehouse's quarantine zone;
* ``POST /inbound/tickets/<id>/quarantine/release`` is the quality-control exit:
  ``PASS`` back to normal stock, ``REJECT`` back to the factory.

Both are scoped to the warehouse of the ticket itself (the query string cannot
address another warehouse); the page key is the inbound/acceptance screen.
"""

from __future__ import annotations

from flask import g, jsonify

from middleware.auth_middleware import (
    check_warehouse_access,
    require_admin_or_page_permission,
    require_auth,
)
from middleware.db import with_db
from schemas.shipyard import (
    QuarantineReleaseRequest,
    QuarantineTicketRequest,
)
from services.shipyard.quarantine_service import (
    create_quarantine,
    release_quarantine,
)
from services.shipyard.receipt_service import get_ticket_context
from utils.validation import validate_body

from . import require_shipyard_roles, shipyard_bp
from .receipts import RECEIPT_WRITE_ROLES


def _ticket_warehouse(ticket_id):
    context = get_ticket_context(g.db, str(ticket_id))
    ok, denied = check_warehouse_access(context.warehouse_id)
    return context, ok, denied


@shipyard_bp.post("/inbound/tickets/<uuid:ticket_id>/quarantine")
@require_auth
@require_shipyard_roles(*RECEIPT_WRITE_ROLES)
@require_admin_or_page_permission("inbound")
@validate_body(QuarantineTicketRequest)
@with_db
def quarantine_inbound_ticket(ticket_id, validated):
    context, ok, denied = _ticket_warehouse(ticket_id)
    if not ok:
        return denied
    payload = create_quarantine(
        g.db,
        warehouse_id=context.warehouse_id,
        ticket_id=str(ticket_id),
        quantity=validated.quantity,
        reason=validated.reason,
        actor=g.current_user["username"],
    )
    return jsonify(payload), 201


@shipyard_bp.post("/inbound/tickets/<uuid:ticket_id>/quarantine/release")
@require_auth
@require_shipyard_roles(*RECEIPT_WRITE_ROLES)
@require_admin_or_page_permission("inbound")
@validate_body(QuarantineReleaseRequest)
@with_db
def release_inbound_ticket_quarantine(ticket_id, validated):
    context, ok, denied = _ticket_warehouse(ticket_id)
    if not ok:
        return denied
    payload = release_quarantine(
        g.db,
        warehouse_id=context.warehouse_id,
        ticket_id=str(ticket_id),
        decision=validated.decision,
        reason=validated.reason,
        bin_id=validated.bin_id,
        actor=g.current_user["username"],
    )
    return jsonify(payload)
