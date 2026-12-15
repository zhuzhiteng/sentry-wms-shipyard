"""Photo governance: tamper check and 90-day retention (D-35 / D-39, B61).

Three read/write surfaces live here:

``verify_photo``        recompute the SHA-256 of the stored bytes and report
                        whether it still matches ``file_sha256``;
``retention_summary``   dry run -- how many photos are past the retention
                        window, how many bytes they hold, and when the oldest
                        surviving photo was taken; writes nothing;
``purge_expired_photos``the only accepted mutation (D-39): clear ``file_bytes``
                        and stamp ``purged_at``. The row, the hash and every
                        other piece of metadata stay, so "this ticket was
                        photographed" is still provable after the purge. One
                        audit row records how many photos and how many bytes.

Nothing here schedules itself: D-39 keeps the purge manual until the deployment
sidecar story settles, exactly like the backup/patrol jobs.
"""

from __future__ import annotations

import hashlib
import logging
import os

from sqlalchemy import text

from constants import (
    ACTION_SHIPYARD_PHOTO_PURGED,
    ACTION_SHIPYARD_PHOTO_VOIDED,
)
from services.audit_service import write_audit_log
from services.shipyard.errors import (
    PhotoAlreadyVoidedError,
    PhotoNotFoundError,
    ShipyardValidationError,
)

_LOGGER = logging.getLogger(__name__)

ENV_RETENTION_DAYS = "SHIPYARD_PHOTO_RETENTION_DAYS"
DEFAULT_RETENTION_DAYS = 90

PURGE_CONFIRMATION = "PURGE"
DEFAULT_PURGE_LIMIT = 200
MAX_PURGE_LIMIT = 1000


def retention_days() -> int:
    """Configured retention window in days, falling back to 90.

    Unlike the ``SENTRY_*`` boot guards (which refuse to start on a typo), the
    task book for B61 asks for a *warning and fallback*: photo retention is a
    housekeeping knob, and a bad value must not take the API down.
    """
    raw = os.getenv(ENV_RETENTION_DAYS)
    if raw is None or not raw.strip():
        return DEFAULT_RETENTION_DAYS
    text_value = raw.strip()
    try:
        days = int(text_value)
    except ValueError:
        _LOGGER.warning(
            "%s=%r is not an integer; falling back to the %d-day default",
            ENV_RETENTION_DAYS,
            raw,
            DEFAULT_RETENTION_DAYS,
        )
        return DEFAULT_RETENTION_DAYS
    if days <= 0:
        _LOGGER.warning(
            "%s=%d is not a positive number of days; falling back to the "
            "%d-day default",
            ENV_RETENTION_DAYS,
            days,
            DEFAULT_RETENTION_DAYS,
        )
        return DEFAULT_RETENTION_DAYS
    return days


def _scope(warehouse_ids: list[int] | None, column: str = "warehouse_id"):
    """Warehouse isolation: ``None`` means ADMIN (no filter)."""
    if warehouse_ids is None:
        return "", {}
    return f" AND {column} = ANY(:scope_ids)", {"scope_ids": list(warehouse_ids)}


def get_photo_bytes(db, *, photo_id: str) -> dict:
    """Load one photo row for the verify endpoint / the file download."""
    row = db.execute(
        text(
            """
            SELECT photo_id, warehouse_id, file_sha256, file_bytes, purged_at,
                   voided_at
              FROM shipyard_photos
             WHERE photo_id = :photo_id
            """
        ),
        {"photo_id": photo_id},
    ).fetchone()
    if row is None:
        raise PhotoNotFoundError("照片不存在", {"photo_id": photo_id})
    return {
        "photo_id": str(row.photo_id),
        "warehouse_id": row.warehouse_id,
        "file_sha256": row.file_sha256,
        "file_bytes": bytes(row.file_bytes) if row.file_bytes is not None else None,
        "purged_at": row.purged_at.isoformat() if row.purged_at else None,
        "voided_at": row.voided_at.isoformat() if row.voided_at else None,
    }


def verify_photo(db, *, photo_id: str, photo: dict | None = None) -> dict:
    """Recompute the digest of the stored bytes (D-35 tamper check)."""
    if photo is None:
        photo = get_photo_bytes(db, photo_id=photo_id)
    voided = photo["voided_at"] is not None
    if photo["purged_at"] is not None:
        return {
            "photo_id": photo["photo_id"],
            "file_sha256": photo["file_sha256"],
            "computed": None,
            "match": None,
            "purged": True,
            "voided": voided,
        }
    computed = hashlib.sha256(photo["file_bytes"] or b"").hexdigest()
    return {
        "photo_id": photo["photo_id"],
        "file_sha256": photo["file_sha256"],
        "computed": computed,
        "match": computed == photo["file_sha256"].strip().lower(),
        "purged": False,
        # D-40: a voided photo keeps its bytes, so the digest still matches.
        "voided": voided,
    }


def void_photo(
    db,
    *,
    photo_id: str,
    reason: str,
    actor: str,
    warehouse_id: int | None = None,
) -> dict:
    """Mark a mistaken upload as void without touching the bytes (D-40)."""
    cleaned = (reason or "").strip()
    if not cleaned:
        raise ShipyardValidationError("必须填写作废原因", {"reason": reason})
    row = db.execute(
        text(
            """
            UPDATE shipyard_photos
               SET voided_at = now(),
                   voided_by = :actor,
                   void_reason = :reason
             WHERE photo_id = :photo_id
               AND voided_at IS NULL
            RETURNING photo_id, voided_at, voided_by, void_reason,
                      file_size, file_sha256
            """
        ),
        {"photo_id": photo_id, "actor": actor, "reason": cleaned},
    ).fetchone()
    if row is None:
        current = db.execute(
            text(
                """
                SELECT voided_at FROM shipyard_photos WHERE photo_id = :photo_id
                """
            ),
            {"photo_id": photo_id},
        ).fetchone()
        if current is None:
            raise PhotoNotFoundError("照片不存在", {"photo_id": photo_id})
        raise PhotoAlreadyVoidedError(
            "照片已经作废，不能重复操作",
            {"photo_id": photo_id, "voided_at": current.voided_at.isoformat()},
        )
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_PHOTO_VOIDED,
        entity_type="shipyard_photo",
        entity_id=0,
        user_id=actor,
        warehouse_id=warehouse_id,
        details={
            "photo_id": str(row.photo_id),
            "reason": row.void_reason,
            "file_size": int(row.file_size),
            "file_sha256": row.file_sha256,
        },
    )
    db.commit()
    return {
        "photo_id": str(row.photo_id),
        "voided_at": row.voided_at.isoformat(),
        "voided_by": row.voided_by,
        "void_reason": row.void_reason,
    }


def retention_summary(db, *, warehouse_ids: list[int] | None) -> dict:
    """Dry run: how much of the photo library is past the retention window."""
    days = retention_days()
    scope, params = _scope(warehouse_ids)
    cutoff_row = db.execute(
        text("SELECT now() - make_interval(days => :days) AS cutoff"),
        {"days": days},
    ).fetchone()
    cutoff = cutoff_row.cutoff
    expired = db.execute(
        text(
            f"""
            SELECT count(*) AS expired_count,
                   COALESCE(sum(file_size), 0) AS expired_bytes
              FROM shipyard_photos
             WHERE purged_at IS NULL
               AND file_bytes IS NOT NULL
               AND created_at < :cutoff
                   {scope}
            """  # nosec B608 - scope is a fixed fragment, values are bound
        ),
        {"cutoff": cutoff, **params},
    ).fetchone()
    oldest = db.execute(
        text(
            f"""
            SELECT min(created_at) AS oldest_created_at
              FROM shipyard_photos
             WHERE purged_at IS NULL
                   {scope}
            """  # nosec B608 - scope is a fixed fragment, values are bound
        ),
        dict(params),
    ).fetchone()
    return {
        "retention_days": days,
        "cutoff": cutoff.isoformat(),
        "expired_count": int(expired.expired_count),
        "expired_bytes": int(expired.expired_bytes),
        "oldest_created_at": (
            oldest.oldest_created_at.isoformat()
            if oldest and oldest.oldest_created_at
            else None
        ),
    }


def _purge_limit(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_PURGE_LIMIT
    if limit <= 0:
        raise ShipyardValidationError(
            "limit 必须是正整数",
            {"limit": limit},
        )
    return min(limit, MAX_PURGE_LIMIT)


def purge_expired_photos(
    db,
    *,
    warehouse_ids: list[int] | None,
    actor: str,
    confirm: str,
    limit: int | None = None,
) -> dict:
    """Clear the bytes of expired photos, keeping every row (D-39)."""
    if confirm != PURGE_CONFIRMATION:
        raise ShipyardValidationError(
            f"需要显式确认：body 传 {{\"confirm\": \"{PURGE_CONFIRMATION}\"}}",
            {"expected": PURGE_CONFIRMATION},
        )
    days = retention_days()
    limit_value = _purge_limit(limit)
    scope, params = _scope(warehouse_ids)
    cutoff_row = db.execute(
        text("SELECT now() - make_interval(days => :days) AS cutoff"),
        {"days": days},
    ).fetchone()
    cutoff = cutoff_row.cutoff
    rows = db.execute(
        text(
            f"""
            UPDATE shipyard_photos
               SET file_bytes = NULL,
                   purged_at = now()
             WHERE photo_id IN (
                 SELECT photo_id
                   FROM shipyard_photos
                  WHERE purged_at IS NULL
                    AND file_bytes IS NOT NULL
                    AND created_at < :cutoff
                        {scope}
                  ORDER BY created_at
                  LIMIT :limit
             )
            RETURNING photo_id, file_size, warehouse_id
            """  # nosec B608 - scope is a fixed fragment, values are bound
        ),
        {"cutoff": cutoff, "limit": limit_value, **params},
    ).fetchall()
    purged_count = len(rows)
    freed_bytes = sum(int(row.file_size) for row in rows)
    audit_warehouse_id = None
    if warehouse_ids is not None and len(warehouse_ids) == 1:
        audit_warehouse_id = warehouse_ids[0]
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_PHOTO_PURGED,
        entity_type="shipyard_photo",
        entity_id=0,
        user_id=actor,
        warehouse_id=audit_warehouse_id,
        details={
            "purged_count": purged_count,
            "freed_bytes": freed_bytes,
            "retention_days": days,
            "cutoff": cutoff.isoformat(),
            "limit": limit_value,
            "warehouse_ids": None if warehouse_ids is None else list(warehouse_ids),
        },
    )
    db.commit()
    return {"purged_count": purged_count, "freed_bytes": freed_bytes}
