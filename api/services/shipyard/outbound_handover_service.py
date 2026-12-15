"""Receiver handover for a loaded outbound order (回单签收, B63 / D-36).

A handover answers one question: *did the receiver take delivery?* It is
deliberately separate from the loading confirmation (D-32) -- loading is the
driver's step, the handover is the other side's receipt, and it may be
back-filled hours later when the signed paper comes back to the office.

D-36 keeps the scope small on purpose:

* ``received_by`` is free text: the person who signs at the dock or at the
  shipyard has no account here;
* ``received_at`` defaults to now but may be back-dated;
* no electronic signature -- the photo of the signed paper *is* the signature;
* repeated back-fill is allowed (a blurred first photo is replaced by adding
  another handover), so the table has no UNIQUE constraint. "The current
  handover" is simply the newest ``received_at``.

Only a ``LOADED`` order can be signed for, mirroring the reversals: the cargo
has to have physically left before somebody can sign for it.

D-35 extension: the handover photo is evidence that has to prove itself, so it
carries the same burned-in watermark as the three exception photos, and it is
stored as ``photo_kind='HANDOVER'`` with ``ticket_id`` NULL -- the anchor is
``outbound_order_id`` (migration 105).
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from sqlalchemy import text

from constants import (
    ACTION_SHIPYARD_OUTBOUND_HANDOVER,
    SHIPYARD_OUTBOUND_ORDER_LOADED,
    SHIPYARD_PHOTO_HANDOVER,
)
from services.audit_service import write_audit_log
from services.shipyard.errors import (
    OutboundOrderNotFoundError,
    OutboundOrderStateConflictError,
)
from services.shipyard.photo_watermark import watermark_photo


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def photo_summary(
    *,
    photo_id,
    photo_kind,
    tag_suffix,
    file_name,
    content_type,
    file_size,
    file_sha256,
    uploaded_by,
    created_at,
    purged_at,
    voided_at,
    void_reason,
) -> dict[str, Any]:
    """The same shape as the outbound photo payload, so one UI can show both.

    Keyword arguments rather than a row because the order detail joins the photo
    onto the handover row (two ``created_at`` columns), while the upload path
    reads a plain ``RETURNING`` row.
    """
    return {
        "photo_id": str(photo_id),
        "photo_kind": photo_kind,
        "tag_suffix": tag_suffix,
        "file_name": file_name,
        "content_type": content_type,
        "file_size": file_size,
        "file_sha256": file_sha256,
        "sha256": file_sha256,
        "purged_at": _iso(purged_at),
        "voided_at": _iso(voided_at),
        "void_reason": void_reason,
        "uploaded_by": uploaded_by,
        "created_at": _iso(created_at),
    }


def handover_payload(row, photo: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "handover_id": str(row.handover_id),
        "received_by": row.received_by,
        "received_at": _iso(row.received_at),
        "note": row.note,
        "photo": photo,
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
    }


def _order(db, outbound_order_id: str, *, for_update: bool):
    lock = "FOR UPDATE" if for_update else ""
    return db.execute(
        text(
            f"""
            SELECT outbound_order_id, warehouse_id, outbound_order_no, status
              FROM shipyard_outbound_orders
             WHERE outbound_order_id = :outbound_order_id
             {lock}
            """  # nosec B608
        ),
        {"outbound_order_id": outbound_order_id},
    ).fetchone()


def _insert_photo(db, *, order, upload, uploaded_by: str):
    content = upload["content"]
    content_type = upload["content_type"]
    # D-35 / B62: watermark the decodable image before hashing it, so the hash
    # covers exactly the bytes the receiver will download later.
    watermarked = watermark_photo(
        db,
        content=content,
        content_type=content_type,
        warehouse_id=order.warehouse_id,
        actor=uploaded_by,
    )
    return db.execute(
        text(
            """
            INSERT INTO shipyard_photos
                (ticket_id, warehouse_id, outbound_order_id, photo_kind,
                 file_name, content_type, file_size, file_sha256, file_bytes,
                 uploaded_by)
            VALUES
                (NULL, :warehouse_id, :outbound_order_id, :photo_kind,
                 :file_name, :content_type, :file_size, :file_sha256,
                 :file_bytes, :uploaded_by)
            RETURNING photo_id, photo_kind, file_name, content_type,
                      file_size, file_sha256, file_bytes, uploaded_by,
                      created_at, purged_at, voided_at, void_reason
            """
        ),
        {
            "warehouse_id": order.warehouse_id,
            "outbound_order_id": str(order.outbound_order_id),
            "photo_kind": SHIPYARD_PHOTO_HANDOVER,
            "file_name": upload["file_name"][:255],
            "content_type": content_type,
            "file_size": len(watermarked),
            "file_sha256": hashlib.sha256(watermarked).hexdigest(),
            "file_bytes": watermarked,
            "uploaded_by": uploaded_by,
        },
    ).fetchone()


def create_handover(
    db,
    *,
    outbound_order_id: str,
    received_by: str,
    received_at: datetime | None,
    note: str | None,
    upload: dict[str, Any] | None,
    created_by: str,
) -> dict[str, Any]:
    """Record one receiver signature; the photo is optional.

    ``upload`` is ``{content, content_type, file_name}`` or ``None``. The bytes
    are already validated (decodable + content type + size) by the route: this
    service only watermarks, hashes and stores them.
    """
    order = _order(db, outbound_order_id, for_update=True)
    if order is None:
        raise OutboundOrderNotFoundError("正式出库单不存在")
    if order.status != SHIPYARD_OUTBOUND_ORDER_LOADED:
        # Signing for an order that has not been loaded would claim a delivery
        # that never happened; details.status lets the client explain why.
        raise OutboundOrderStateConflictError(
            "只有已完成装车的出库单可以签收",
            {
                "status": order.status,
                "expected": SHIPYARD_OUTBOUND_ORDER_LOADED,
                "outbound_order_id": str(order.outbound_order_id),
                "outbound_order_no": order.outbound_order_no,
            },
        )

    photo_row = (
        _insert_photo(db, order=order, upload=upload, uploaded_by=created_by)
        if upload
        else None
    )
    handover = db.execute(
        text(
            """
            INSERT INTO shipyard_outbound_handovers
                (warehouse_id, outbound_order_id, received_by, received_at,
                 note, photo_id, created_by)
            VALUES
                (:warehouse_id, :outbound_order_id, :received_by,
                 COALESCE(:received_at, NOW()), :note, :photo_id, :created_by)
            RETURNING handover_id, received_by, received_at, note,
                      created_by, created_at
            """
        ),
        {
            "warehouse_id": order.warehouse_id,
            "outbound_order_id": str(order.outbound_order_id),
            "received_by": received_by,
            "received_at": received_at,
            "note": note,
            "photo_id": str(photo_row.photo_id) if photo_row else None,
            "created_by": created_by,
        },
    ).fetchone()

    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_OUTBOUND_HANDOVER,
        entity_type="shipyard_outbound_order",
        entity_id=0,
        user_id=created_by,
        warehouse_id=order.warehouse_id,
        details={
            "outbound_order_id": str(order.outbound_order_id),
            "outbound_order_no": order.outbound_order_no,
            "handover_id": str(handover.handover_id),
            "received_by": received_by,
            "received_at": _iso(handover.received_at),
            "note": note,
            "photo_id": str(photo_row.photo_id) if photo_row else None,
            "has_photo": photo_row is not None,
        },
    )
    db.commit()

    photo = (
        photo_summary(
            photo_id=photo_row.photo_id,
            photo_kind=photo_row.photo_kind,
            tag_suffix=None,
            file_name=photo_row.file_name,
            content_type=photo_row.content_type,
            file_size=photo_row.file_size,
            file_sha256=photo_row.file_sha256,
            uploaded_by=photo_row.uploaded_by,
            created_at=photo_row.created_at,
            purged_at=photo_row.purged_at,
            voided_at=photo_row.voided_at,
            void_reason=photo_row.void_reason,
        )
        if photo_row
        else None
    )
    return {
        "handover": handover_payload(handover, photo),
        "photo": photo,
    }

