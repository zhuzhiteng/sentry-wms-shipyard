"""Photo governance: tamper verification and 90-day retention (B61 / D-35, D-39).

Three endpoints:

``GET  /shipyard/photos/<photo_id>/verify``  read-only digest check, login +
                                            warehouse isolation only;
``GET  /shipyard/photos/retention``          supervisor/ADMIN, page key
                                            ``shipyard-outbound``, dry run;
``POST /shipyard/photos/purge``              same gate, needs ``confirm: "PURGE"``.

The retention window is global configuration; the queries stay scoped to the
caller's warehouses, so a supervisor of one warehouse cannot see or purge the
photo library of another (ADMIN keeps the full view, as everywhere else).
"""

from __future__ import annotations

from functools import wraps

from flask import g, jsonify

from middleware.auth_middleware import (
    check_warehouse_access,
    require_admin_or_page_permission,
    require_auth,
)
from middleware.db import with_db
from schemas.shipyard import (
    PurgeShipyardPhotosRequest,
    VoidShipyardPhotoRequest,
)
from services.shipyard.photo_governance_service import (
    get_photo_bytes,
    purge_expired_photos,
    retention_summary,
    verify_photo,
    void_photo,
)
from utils.validation import validate_body

from . import require_shipyard_roles, shipyard_bp

PHOTO_PAGE = "shipyard-outbound"
PHOTO_GOVERNANCE_ROLES = ("SHIPYARD_MANAGER",)
# A photo can be an inbound (receipt) photo or an outbound one; verifying it is
# a read on the same resource the viewer already shows, so either page key is
# enough. The one-page gate used everywhere else cannot express that, hence the
# small local decorator (the project-wide rule "every shipyard route needs a
# page permission" still holds -- see test_shipyard_permission_matrix).
VERIFY_PAGES = ("inbound", "shipyard-outbound")


def _require_verify_page(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        allowed = g.current_user.get("allowed_pages")
        if allowed is None or set(allowed) & set(VERIFY_PAGES):
            return view(*args, **kwargs)
        return jsonify(
            {
                "error": "Permission denied",
                "page_key": "inbound|shipyard-outbound",
            }
        ), 403

    return wrapped


def _scope_warehouse_ids():
    """``None`` means ADMIN (all warehouses)."""
    user = g.current_user
    if user.get("role") == "ADMIN":
        return None
    return list(user.get("warehouse_ids") or [])


@shipyard_bp.get("/photos/<uuid:photo_id>/verify")
@require_auth
@_require_verify_page
@with_db
def verify_shipyard_photo(photo_id):
    photo = get_photo_bytes(g.db, photo_id=str(photo_id))
    ok, denied = check_warehouse_access(photo["warehouse_id"])
    if not ok:
        return denied
    return jsonify(verify_photo(g.db, photo_id=str(photo_id), photo=photo))


@shipyard_bp.get("/photos/retention")
@require_auth
@require_shipyard_roles(*PHOTO_GOVERNANCE_ROLES)
@require_admin_or_page_permission(PHOTO_PAGE)
@with_db
def shipyard_photo_retention():
    return jsonify(
        retention_summary(g.db, warehouse_ids=_scope_warehouse_ids())
    )


@shipyard_bp.post("/photos/purge")
@require_auth
@require_shipyard_roles(*PHOTO_GOVERNANCE_ROLES)
@require_admin_or_page_permission(PHOTO_PAGE)
@validate_body(PurgeShipyardPhotosRequest)
@with_db
def purge_shipyard_photos(validated):
    return jsonify(
        purge_expired_photos(
            g.db,
            warehouse_ids=_scope_warehouse_ids(),
            actor=g.current_user["username"],
            confirm=validated.confirm,
            limit=validated.limit,
        )
    )


@shipyard_bp.post("/photos/<uuid:photo_id>/void")
@require_auth
@require_shipyard_roles(*PHOTO_GOVERNANCE_ROLES)
@require_admin_or_page_permission(PHOTO_PAGE)
@validate_body(VoidShipyardPhotoRequest)
@with_db
def void_shipyard_photo(photo_id, validated):
    photo = get_photo_bytes(g.db, photo_id=str(photo_id))
    ok, denied = check_warehouse_access(photo["warehouse_id"])
    if not ok:
        return denied
    return jsonify(
        void_photo(
            g.db,
            photo_id=str(photo_id),
            reason=validated.reason,
            actor=g.current_user["username"],
            warehouse_id=photo["warehouse_id"],
        )
    )
