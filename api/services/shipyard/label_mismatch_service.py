"""Shipyard label mismatches (错件记录, D-23 / B34, D-47 / B70).

A receipt is rejected when the pallet label disagrees with the ticket or the
manifest line; before this module the rejection left no trace, so the D-22
"厂家交付质量" report had no mismatch source. A mismatch is now recorded when
recognition itself reports one (D-47), and a rejected confirmation writes it
only if the same photo was not already recorded.

One photo records at most one mismatch: the recognition payload carries
``photo_id`` / ``recognition_id`` and the partial unique index on ``photo_id``
makes a replay a no-op (no second row, no second audit entry). Historical rows
keep NULL ``photo_id``.

On the receipt-rejection path the write is best-effort and deliberately
isolated: it runs in its own session *after* the request transaction has been
rolled back, so a failed insert can never change the rejection the caller
already received (D-23).
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import text

import models.database as _db
from constants import ACTION_SHIPYARD_LABEL_MISMATCHED
from services.audit_service import write_audit_log

_LOGGER = logging.getLogger(__name__)


def record_label_mismatch(db, *, payload: dict[str, Any]) -> str:
    """Insert one mismatch row and its audit entry; returns the mismatch id.

    Idempotent per ``photo_id``: the partial unique index rejects a second row
    for the same photo, in which case the existing row id is returned and no
    second audit entry is written. Payloads without a photo (historical/receipt
    fallback) insert as before.
    """
    fields = list(payload.get("fields") or [])
    photo_id = payload.get("photo_id")
    recognition_id = payload.get("recognition_id")
    row = db.execute(
        text(
            """
            INSERT INTO shipyard_label_mismatches
                (warehouse_id, ticket_id, manifest_id, ship_no,
                 manufacturer_name, scanned_fields, expected_fields, actor,
                 photo_id, recognition_id)
            VALUES
                (:warehouse_id, CAST(:ticket_id AS uuid),
                 CAST(:manifest_id AS uuid), :ship_no, :manufacturer_name,
                 CAST(:scanned_fields AS jsonb), CAST(:expected_fields AS jsonb),
                 :actor, CAST(:photo_id AS uuid), CAST(:recognition_id AS uuid))
            ON CONFLICT (photo_id) WHERE photo_id IS NOT NULL DO NOTHING
            RETURNING mismatch_id
            """
        ),
        {
            "warehouse_id": payload["warehouse_id"],
            "ticket_id": payload["ticket_id"],
            "manifest_id": payload["manifest_id"],
            "ship_no": payload.get("ship_no"),
            "manufacturer_name": payload.get("manufacturer_name"),
            "scanned_fields": json.dumps(payload.get("scanned_fields") or {}),
            "expected_fields": json.dumps(payload.get("expected_fields") or {}),
            "actor": payload["actor"],
            "photo_id": photo_id,
            "recognition_id": recognition_id,
        },
    ).fetchone()
    if row is None:
        existing = db.execute(
            text(
                """
                SELECT mismatch_id
                  FROM shipyard_label_mismatches
                 WHERE photo_id = CAST(:photo_id AS uuid)
                """
            ),
            {"photo_id": photo_id},
        ).fetchone()
        return str(existing.mismatch_id)
    mismatch_id = row.mismatch_id
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_LABEL_MISMATCHED,
        entity_type="shipyard_label_mismatch",
        entity_id=0,
        user_id=payload["actor"],
        warehouse_id=payload["warehouse_id"],
        details={
            "mismatch_id": str(mismatch_id),
            "ticket_id": payload["ticket_id"],
            "manifest_id": payload["manifest_id"],
            "ship_no": payload.get("ship_no"),
            "manufacturer_name": payload.get("manufacturer_name"),
            "fields": fields,
            "photo_id": photo_id,
            "recognition_id": recognition_id,
        },
    )
    return str(mismatch_id)


def try_record_label_mismatch(payload: dict[str, Any] | None) -> None:
    """Best-effort write in a fresh session; never raises (D-23)."""
    if not payload:
        return
    session = _db.SessionLocal()
    try:
        record_label_mismatch(session, payload=payload)
        session.commit()
    except Exception:
        session.rollback()
        _LOGGER.warning(
            "label mismatch record failed for ticket %s",
            payload.get("ticket_id"),
            exc_info=True,
        )
    finally:
        session.close()
