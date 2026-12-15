"""Request schemas for the shipyard warehouse domain."""

from datetime import date
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from constants import (
    SHIPYARD_SHORTAGE_IN_TRANSIT,
    SHIPYARD_SHORTAGE_REPORTED,
    SHIPYARD_STATUS_ACTIVE,
    SHIPYARD_STATUS_INACTIVE,
)
from services.shipyard.acceptance_parser import ITEM_FIELDS, SINGLE_FIELDS


def _strip_text(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip()


def _strip_required_text(value: str) -> str:
    text = value.strip()
    if not text:
        raise ValueError("must not be blank")
    return text


class CreateProjectBindingRequest(BaseModel):
    ship_no: str = Field(..., min_length=1, max_length=64)
    engineering_no: str = Field(default="", max_length=64)
    production_drawing_no: str = Field(default="", max_length=128)
    manufacturer_name: str = Field(default="", max_length=200)
    effective_from: AwareDatetime | None = None

    @field_validator("ship_no")
    @classmethod
    def strip_required_ship_no(cls, value: str) -> str:
        return _strip_required_text(value)

    @field_validator(
        "engineering_no",
        "production_drawing_no",
        "manufacturer_name",
    )
    @classmethod
    def strip_binding_fields(cls, value: str) -> str:
        return value.strip()


class UpdateProjectBindingRequest(BaseModel):
    ship_no: str | None = Field(None, min_length=1, max_length=64)
    engineering_no: str | None = Field(None, max_length=64)
    production_drawing_no: str | None = Field(None, max_length=128)
    manufacturer_name: str | None = Field(None, max_length=200)
    status: str | None = Field(None, max_length=16)
    effective_from: AwareDatetime | None = None
    effective_to: AwareDatetime | None = None

    @field_validator("ship_no")
    @classmethod
    def strip_optional_ship_no(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required_text(value)

    @field_validator(
        "engineering_no",
        "production_drawing_no",
        "manufacturer_name",
    )
    @classmethod
    def strip_optional_binding_fields(cls, value: str | None) -> str | None:
        return _strip_text(value)

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str | None) -> str | None:
        if value is not None and value not in (
            SHIPYARD_STATUS_ACTIVE,
            SHIPYARD_STATUS_INACTIVE,
        ):
            raise ValueError("status must be ACTIVE or INACTIVE")
        return value


class CreateZoneShipMappingRequest(BaseModel):
    warehouse_id: int = Field(..., gt=0)
    bin_id: int = Field(..., gt=0)
    ship_no: str = Field(..., min_length=1, max_length=64)
    is_primary: bool = True
    effective_from: AwareDatetime | None = None
    effective_to: AwareDatetime | None = None

    @field_validator("ship_no")
    @classmethod
    def strip_ship_no(cls, value: str) -> str:
        return _strip_required_text(value)


class UpdateZoneShipMappingRequest(BaseModel):
    bin_id: int | None = Field(None, gt=0)
    ship_no: str | None = Field(None, min_length=1, max_length=64)
    is_primary: bool | None = None
    status: str | None = Field(None, max_length=16)
    effective_from: AwareDatetime | None = None
    effective_to: AwareDatetime | None = None

    @field_validator("ship_no")
    @classmethod
    def strip_optional_ship_no(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required_text(value)

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str | None) -> str | None:
        if value is not None and value not in (
            SHIPYARD_STATUS_ACTIVE,
            SHIPYARD_STATUS_INACTIVE,
        ):
            raise ValueError("status must be ACTIVE or INACTIVE")
        return value


class ConfirmInboundManifestRequest(BaseModel):
    """Confirmation intentionally carries no editable location or quantity."""


class VoidInboundManifestRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def strip_reason(cls, value: str) -> str:
        return _strip_required_text(value)


class ReceiptPalletRequest(BaseModel):
    tag_suffix: str = Field(..., pattern=r"^[1-9][0-9]*-[1-9][0-9]*$")
    photo_id: UUID
    label_recognition_id: UUID

    @field_validator("tag_suffix", mode="before")
    @classmethod
    def strip_receipt_suffix(cls, value: str) -> str:
        return _strip_required_text(value)


class ReceiptSplitRequest(BaseModel):
    """One group of pallets that does not fit the source ticket's bin (D-25)."""

    bin_id: int = Field(..., gt=0)
    tag_suffixes: list[str] = Field(..., min_length=1, max_length=100)
    reason: str = Field(..., min_length=1, max_length=500)

    @field_validator("tag_suffixes")
    @classmethod
    def strip_tag_suffixes(cls, value: list[str]) -> list[str]:
        return [_strip_required_text(item) for item in value]

    @field_validator("reason")
    @classmethod
    def strip_split_reason(cls, value: str) -> str:
        return _strip_required_text(value)


class ReceiveTicketRequest(BaseModel):
    idempotency_key: str = Field(..., min_length=8, max_length=128)
    received_quantity: Decimal = Field(
        ...,
        gt=0,
        max_digits=18,
        decimal_places=3,
    )
    difference_reason: str | None = Field(None, max_length=500)
    client_device_id: str | None = Field(None, max_length=128)
    pallets: list[ReceiptPalletRequest] = Field(..., min_length=1, max_length=100)
    splits: list[ReceiptSplitRequest] | None = Field(None, max_length=5)
    group_photo_id: UUID | None = None
    area_photo_id: UUID | None = None
    difference_photo_id: UUID | None = None

    @field_validator("idempotency_key", mode="before")
    @classmethod
    def strip_idempotency_key(cls, value: str) -> str:
        return _strip_required_text(value)

    @field_validator(
        "difference_reason",
        "client_device_id",
    )
    @classmethod
    def strip_optional_receipt_fields(cls, value: str | None) -> str | None:
        return _strip_text(value) or None


class ShortageReportRequest(BaseModel):
    status: Literal[
        SHIPYARD_SHORTAGE_REPORTED,
        SHIPYARD_SHORTAGE_IN_TRANSIT,
    ]
    note: str = Field(..., min_length=1, max_length=500)

    @field_validator("note")
    @classmethod
    def strip_shortage_note(cls, value: str) -> str:
        return _strip_required_text(value)


class ConfirmOutboundManifestRequest(BaseModel):
    """Confirmation uses the server-side allocation preview."""


class OutboundPalletEvidenceRequest(BaseModel):
    tag_suffix: str = Field(..., pattern=r"^[1-9][0-9]*-[1-9][0-9]*$")
    photo_id: UUID
    label_recognition_id: UUID

    @field_validator("tag_suffix")
    @classmethod
    def strip_outbound_scan_suffix(cls, value: str) -> str:
        return _strip_required_text(value)


class OutboundExceptionEvidenceRequest(BaseModel):
    """One pallet released without OCR: three photos + a reason (D-31).

    The photos are ids of pictures already uploaded through
    ``POST /outbound/tasks/<task_id>/exception-photos``; the server re-checks
    kind, owner and uniqueness so a photo cannot be reused across pallets.
    """

    model_config = ConfigDict(extra="forbid")

    tag_suffix: str = Field(..., pattern=r"^[1-9][0-9]*-[1-9][0-9]*$")
    reason: str = Field(..., min_length=1, max_length=500)
    physical_photo_id: UUID
    area_photo_id: UUID
    note_photo_id: UUID

    @field_validator("tag_suffix")
    @classmethod
    def strip_exception_suffix(cls, value: str) -> str:
        return _strip_required_text(value)

    @field_validator("reason")
    @classmethod
    def strip_exception_reason(cls, value: str) -> str:
        return _strip_required_text(value)


class ConfirmOutboundTaskRequest(BaseModel):
    idempotency_key: str = Field(..., min_length=8, max_length=128)
    client_device_id: str | None = Field(None, max_length=128)
    # A ticket may be confirmed with only exception pallets, only scanned
    # pallets, or a mix; the service requires at least one of the two.
    pallets: list[OutboundPalletEvidenceRequest] = Field(
        default_factory=list,
        max_length=100,
    )
    exceptions: list[OutboundExceptionEvidenceRequest] = Field(
        default_factory=list,
        max_length=100,
    )

    @field_validator("idempotency_key", mode="before")
    @classmethod
    def strip_outbound_idempotency_key(cls, value: str) -> str:
        return _strip_required_text(value)

    @field_validator("client_device_id")
    @classmethod
    def strip_outbound_client_device(cls, value: str | None) -> str | None:
        return _strip_text(value) or None


class ConfirmOutboundLoadingRequest(BaseModel):
    idempotency_key: str = Field(..., min_length=8, max_length=128)
    client_device_id: str | None = Field(None, max_length=128)
    notes: str | None = Field(None, max_length=500)

    @field_validator("idempotency_key", mode="before")
    @classmethod
    def strip_loading_idempotency_key(cls, value: str) -> str:
        return _strip_required_text(value)

    @field_validator("client_device_id", "notes")
    @classmethod
    def strip_loading_optional(cls, value: str | None) -> str | None:
        return _strip_text(value) or None


class UnloadOutboundOrderRequest(BaseModel):
    """Void a loading confirmation (撤装车, B41 / D-26).

    Only the reason is accepted: where the cargo actually is cannot be
    declared in the system, so nothing else may be forced by the caller.
    """

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def strip_unload_reason(cls, value: str) -> str:
        return _strip_required_text(value)


class CreateOutboundReturnRequest(BaseModel):
    """Put one whole ticket of a loaded order back into stock (退回入库, B53).

    The quantity is never accepted from the caller: it is derived from the
    ticket's latest OUTBOUND ledger row (D-27), so a return can only undo the
    movement the system itself recorded.
    """

    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    reason: str = Field(..., min_length=1, max_length=500)
    idempotency_key: str = Field(..., min_length=8, max_length=128)
    client_device_id: str | None = Field(None, max_length=128)

    @field_validator("reason", "idempotency_key", mode="before")
    @classmethod
    def strip_return_required(cls, value: str) -> str:
        return _strip_required_text(value)

    @field_validator("client_device_id")
    @classmethod
    def strip_return_client_device(cls, value: str | None) -> str | None:
        return _strip_text(value) or None


# --- Manual outbound manifest (B22) ---------------------------------------
# A manual manifest is created directly as PARSED, so every NOT NULL column of
# shipyard_outbound_manifest_lines must be produced here; a field left out
# would only fail at confirm time instead of answering 422 on creation.
class ManualOutboundManifestLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ship_no: str = Field(..., min_length=1, max_length=64)
    engineering_no: str | None = Field(default=None, max_length=64)
    production_drawing_no: str = Field(..., min_length=1, max_length=128)
    manufacturer_name: str | None = Field(default=None, max_length=200)
    material_code: str = Field(..., min_length=1, max_length=128)
    item_name: str = Field(..., min_length=1, max_length=255)
    item_spec: str | None = Field(default=None, max_length=500)
    demand_quantity: Decimal = Field(..., gt=0, max_digits=18, decimal_places=3)
    unit: str | None = Field(default=None, max_length=32)
    demand_date: date | None = None
    expected_pallet_count: int | None = Field(default=None, gt=0)

    # Blank required columns are rejected here instead of at INSERT time, so a
    # hand-typed " " answers 422 rather than a database constraint error.
    @field_validator("ship_no", "production_drawing_no", "material_code", "item_name")
    @classmethod
    def strip_manual_required_text(cls, value: str) -> str:
        return _strip_required_text(value)

    @field_validator("engineering_no", "manufacturer_name")
    @classmethod
    def strip_manual_optional_text(cls, value: str | None) -> str | None:
        return _strip_text(value) or None

    @field_validator("item_spec")
    @classmethod
    def strip_manual_spec(cls, value: str | None) -> str | None:
        return _strip_text(value) or None

    @field_validator("unit")
    @classmethod
    def strip_manual_unit(cls, value: str | None) -> str | None:
        text = _strip_text(value)
        if text is not None and not text:
            raise ValueError("must not be blank")
        return text


class ManualOutboundManifestRequest(BaseModel):
    """Handwritten outbound demand; the warehouse is part of the body.

    The route checks warehouse_id before pydantic so a missing or non-integer
    warehouse answers 400 invalid_warehouse_id instead of 422.

    ``parent_manifest_id`` + ``change_reason`` turn the request into a change
    order (D-29): the new manifest is still built from the typed ``lines``, the
    pair only records what it was derived from. The route enforces that the two
    fields are given together (400), so a payload without a parent stays byte
    for byte the pre-B46 one.
    """

    model_config = ConfigDict(extra="forbid")

    warehouse_id: int
    factory_shipment_no: str = Field(..., min_length=1, max_length=128)
    manifest_no: str | None = Field(default=None, max_length=128)
    parent_manifest_id: UUID | None = None
    change_reason: str | None = Field(default=None, max_length=500)
    lines: list[ManualOutboundManifestLine] = Field(
        ...,
        min_length=1,
        max_length=200,
    )

    @field_validator("factory_shipment_no")
    @classmethod
    def strip_manual_factory_no(cls, value: str) -> str:
        return _strip_required_text(value)

    @field_validator("manifest_no")
    @classmethod
    def strip_manual_manifest_no(cls, value: str | None) -> str | None:
        return _strip_text(value) or None

    @field_validator("change_reason")
    @classmethod
    def strip_manual_change_reason(cls, value: str | None) -> str | None:
        return _strip_text(value) or None


# --- Arrival acceptance sheet manual revision (B18) -----------------------
# The key whitelists come from the B16 parser contract: a key outside them
# would be stored in parsed JSONB but never rendered by any client, so it is
# rejected instead of silently kept.
_ACCEPTANCE_QUANTITY_FIELDS = frozenset(
    {
        "supplied_quantity",
        "ordered_quantity",
        "qualified_quantity",
        "unqualified_quantity",
    }
)


def _clean_acceptance_fields(value: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(value) - set(SINGLE_FIELDS))
    if unknown:
        raise ValueError(f"未知字段：{', '.join(unknown)}")
    cleaned: dict[str, Any] = {}
    for key, raw in value.items():
        if key == "urgent":
            if raw is not None and not isinstance(raw, bool):
                raise ValueError("urgent 只接受布尔值或 null")
            cleaned[key] = raw
        elif raw is None:
            cleaned[key] = None
        elif not isinstance(raw, str):
            raise ValueError(f"{key} 只接受字符串或 null")
        else:
            cleaned[key] = raw.strip() or None
    return cleaned


def _clean_acceptance_items(value: list[Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for index, raw in enumerate(value):
        if not isinstance(raw, dict):
            raise ValueError(f"items[{index}] 必须是对象")
        unknown = sorted(set(raw) - set(ITEM_FIELDS))
        if unknown:
            raise ValueError(f"items[{index}] 含未知字段：{', '.join(unknown)}")
        row: dict[str, Any] = {}
        # Normalise every row to the full B16 key set so the stored payload
        # keeps one shape whether a row came from OCR or from this endpoint.
        for key in ITEM_FIELDS:
            cell = raw.get(key)
            if key in _ACCEPTANCE_QUANTITY_FIELDS:
                if cell is not None and (
                    isinstance(cell, bool) or not isinstance(cell, (int, float))
                ):
                    raise ValueError(f"items[{index}].{key} 只接受数字或 null")
                row[key] = cell
                continue
            if cell is not None and not isinstance(cell, str):
                raise ValueError(f"items[{index}].{key} 只接受字符串或 null")
            row[key] = (cell.strip() or None) if isinstance(cell, str) else None
        items.append(row)
    return items


class AcceptanceSheetRevisionRequest(BaseModel):
    """Manual correction of an OCR-parsed arrival acceptance sheet.

    Only the parsed payload moves: the archived photo, its SHA, the OCR
    status and the manifest link are never touched by a revision.
    """

    model_config = ConfigDict(extra="forbid")

    fields: dict[str, Any] | None = None
    items: list[dict[str, Any]] | None = None
    revision_note: str | None = Field(None, min_length=1, max_length=500)

    @field_validator("fields")
    @classmethod
    def validate_fields(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if value is None else _clean_acceptance_fields(value)

    @field_validator("items")
    @classmethod
    def validate_items(
        cls,
        value: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]] | None:
        return None if value is None else _clean_acceptance_items(value)

    @field_validator("revision_note")
    @classmethod
    def strip_revision_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        note = value.strip()
        if not note:
            raise ValueError("revision_note 不能为空")
        return note

    @model_validator(mode="after")
    def require_a_change(self) -> "AcceptanceSheetRevisionRequest":
        # An empty fields object is a no-op: reject it unless items are sent
        # (an explicitly empty items list is meaningful -- it clears the table).
        if not self.fields and self.items is None:
            raise ValueError("fields 与 items 至少提供一个")
        return self


class TicketMoveRequest(BaseModel):
    """Move an in-stock cargo ticket to another bin (区域改派, B24).

    The warehouse is not part of the body: it is derived from the ticket so a
    caller cannot address a bin of a warehouse it has no access to.

    ``temporary`` (B44 / D-28) is tri-state and defaults to "leave the marker
    alone": ``true`` marks the ticket as parked temporarily (reason reused as
    the temporary reason), ``false`` clears the marker.
    """

    bin_id: int = Field(..., gt=0)
    reason: str = Field(..., min_length=1, max_length=500)
    temporary: bool | None = None

    @field_validator("reason")
    @classmethod
    def strip_move_reason(cls, value: str) -> str:
        return _strip_required_text(value)


class ManualTicketSplitRequest(BaseModel):
    """Split an in-stock ticket by pallet selection (在库票手动拆票, B68 / D-44).

    The quantity is derived from the selected pallets' shares on the ticket;
    the caller only names the pallets and gives a reason. The warehouse comes
    from the ticket itself.
    """

    model_config = ConfigDict(extra="forbid")

    tag_suffixes: list[str] = Field(..., min_length=1, max_length=100)
    reason: str = Field(..., min_length=1, max_length=500)

    @field_validator("tag_suffixes")
    @classmethod
    def strip_manual_split_suffixes(cls, value: list[str]) -> list[str]:
        return [_strip_required_text(item) for item in value]

    @field_validator("reason")
    @classmethod
    def strip_manual_split_reason(cls, value: str) -> str:
        return _strip_required_text(value)


class ReverseOutboundTaskRequest(BaseModel):
    """Reverse one whole-ticket outbound confirmation (出库撤销, B26).

    Only the reason is accepted: the warehouse comes from the outbound task
    and the effect is derived server-side, so no quantity or status can be
    forced by the caller.
    """

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def strip_reverse_reason(cls, value: str) -> str:
        return _strip_required_text(value)


class ResolveOutboundReversalRequest(BaseModel):
    """Resolve a pending reversal: restock the ticket or return it (B26)."""

    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(None, max_length=500)

    @field_validator("note")
    @classmethod
    def strip_reversal_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        note = value.strip()
        return note or None


class CreateCountSessionRequest(BaseModel):
    """Open one cycle count for a first-level zone (盘点, B28)."""

    model_config = ConfigDict(extra="forbid")

    warehouse_id: int = Field(..., gt=0)
    zone_id: int = Field(..., gt=0)
    note: str | None = Field(None, max_length=500)

    @field_validator("note")
    @classmethod
    def strip_count_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        note = value.strip()
        return note or None


class CountLineEntry(BaseModel):
    """One counted quantity inside a bulk line update."""

    model_config = ConfigDict(extra="forbid")

    line_id: UUID
    counted_quantity: Decimal | None = Field(
        None, ge=0, max_digits=18, decimal_places=3
    )
    note: str | None = Field(None, max_length=500)

    @field_validator("note")
    @classmethod
    def strip_line_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        note = value.strip()
        return note or None


class UpdateCountLinesRequest(BaseModel):
    """Record counted quantities on a DRAFT count (盘点录入, B28).

    A null ``counted_quantity`` means "not counted yet", which keeps the
    session out of SUBMITTED. Only lines belonging to the count may be sent.
    """

    model_config = ConfigDict(extra="forbid")

    lines: list[CountLineEntry] = Field(..., min_length=1, max_length=500)


class CloseReceiptExceptionRequest(BaseModel):
    """Close one receipt exception with the chosen outcome (D-19, B30)."""

    model_config = ConfigDict(extra="forbid")

    resolution: Literal[
        "REPLENISHED", "ACCEPTED", "RETURNED", "ADJUSTED", "QUARANTINED"
    ]
    note: str | None = Field(None, max_length=500)

    @field_validator("note")
    @classmethod
    def strip_close_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        note = value.strip()
        return note or None


class BackfillReceiptExceptionsRequest(BaseModel):
    """Ask the one-off backfill to fill missing exceptions of a warehouse."""

    model_config = ConfigDict(extra="forbid")

    warehouse_id: int = Field(..., gt=0)


class QuarantineTicketRequest(BaseModel):
    """Split the rejected share of a ticket into quarantine (D-37 / D-38)."""

    model_config = ConfigDict(extra="forbid")

    quantity: Decimal = Field(..., gt=0, max_digits=18, decimal_places=3)
    reason: str = Field(..., min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def strip_quarantine_reason(cls, value: str) -> str:
        return _strip_required_text(value)


class QuarantineReleaseRequest(BaseModel):
    """One of the two quarantine exits (D-38).

    ``PASS`` puts the ticket back into normal stock and needs the normal-area
    bin it returns to; ``REJECT`` sends it back to the factory (``CANCELLED``).
    """

    model_config = ConfigDict(extra="forbid")

    decision: Literal["PASS", "REJECT"]
    reason: str = Field(..., min_length=1, max_length=500)
    bin_id: int | None = Field(None, gt=0)

    @field_validator("reason")
    @classmethod
    def strip_release_reason(cls, value: str) -> str:
        return _strip_required_text(value)


class UpdateReceiptExceptionLineRequest(BaseModel):
    """Manual quality-verdict entry on one exception line (D-37).

    Recording the numbers is deliberately separate from quarantining the stock:
    the operator first writes down what the acceptance sheet missed, then splits
    the rejected share off with the quarantine endpoint.
    """

    model_config = ConfigDict(extra="forbid")

    accepted_quantity: Decimal | None = Field(
        None, ge=0, max_digits=18, decimal_places=3
    )
    rejected_quantity: Decimal | None = Field(
        None, ge=0, max_digits=18, decimal_places=3
    )
    rejected_reason: str | None = Field(None, max_length=500)

    @field_validator("rejected_reason")
    @classmethod
    def strip_rejected_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        reason = value.strip()
        return reason or None


class PurgeShipyardPhotosRequest(BaseModel):
    """Clear the bytes of photos past the retention window (D-39, B61).

    ``confirm`` is a literal so an accidental POST without the operator typing
    the word cannot wipe a photo library. ``limit`` guards the blast radius of
    one call; the service clamps it to 1..1000 with a 200 default.
    """

    model_config = ConfigDict(extra="forbid")

    confirm: Literal["PURGE"]
    limit: int | None = Field(None, gt=0, le=1000)

class VoidShipyardPhotoRequest(BaseModel):
    """Mark a mistaken upload as void (D-40, B61).

    The bytes stay: a voided photo is still readable and its digest still
    matches, so the record survives while the upload is marked as a mistake.
    """

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def strip_void_reason(cls, value: str) -> str:
        reason = value.strip()
        if not reason:
            raise ValueError("必须填写作废原因")
        return reason
