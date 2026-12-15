"""Typed errors shared by the shipyard API and service layer."""

from __future__ import annotations

from typing import Any


class ShipyardServiceError(Exception):
    code = "shipyard_error"
    status_code = 400

    def __init__(self, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class ShipyardNotFoundError(ShipyardServiceError):
    code = "shipyard_not_found"
    status_code = 404


class ShipyardConflictError(ShipyardServiceError):
    code = "shipyard_conflict"
    status_code = 409


class ShipyardValidationError(ShipyardServiceError):
    code = "shipyard_validation_error"
    status_code = 400


class ShipyardStateError(ShipyardServiceError):
    code = "shipyard_state_conflict"
    status_code = 409


class ManifestNotFoundError(ShipyardNotFoundError):
    code = "manifest_not_found"


class ManifestStateError(ShipyardStateError):
    code = "manifest_state_conflict"


class DuplicateManifestFileError(ShipyardConflictError):
    code = "duplicate_manifest_file"


class ZoneConfigurationError(ShipyardServiceError):
    code = "zone_configuration_required"
    status_code = 422


class BindingConfigurationError(ShipyardServiceError):
    code = "binding_configuration_required"
    status_code = 422


class WarehouseNotFoundError(ShipyardNotFoundError):
    code = "warehouse_not_found"


class ConfigConflictError(ShipyardConflictError):
    code = "shipyard_config_conflict"


class TicketNotFoundError(ShipyardNotFoundError):
    code = "ticket_not_found"


class TicketStateError(ShipyardStateError):
    code = "ticket_state_conflict"


class TicketSplitEmptySourceError(ShipyardServiceError):
    code = "ticket_split_would_empty_source"
    status_code = 422


class TicketSplitSelectionError(ShipyardValidationError):
    """Manual in-stock ticket split: bad pallet selection (B68 / D-44)."""

    code = "ticket_split_selection_invalid"


class PalletValidationError(ShipyardServiceError):
    code = "pallet_validation_failed"
    status_code = 422


class PalletDuplicateError(ShipyardConflictError):
    code = "pallet_duplicate"


class PhotoValidationError(ShipyardServiceError):
    code = "photo_validation_failed"
    status_code = 422


class PhotoNotFoundError(ShipyardNotFoundError):
    code = "photo_not_found"


class PhotoPurgedError(ShipyardServiceError):
    """The bytes of this photo were cleared by the retention purge (D-39)."""

    code = "photo_purged"
    status_code = 410


class PhotoAlreadyVoidedError(ShipyardConflictError):
    """A mistaken upload can only be voided once (D-40)."""

    code = "photo_already_voided"


class ShortageStateError(ShipyardStateError):
    code = "shortage_state_conflict"


class OutboundManifestNotFoundError(ShipyardNotFoundError):
    code = "outbound_manifest_not_found"


class OutboundManifestStateError(ShipyardStateError):
    code = "outbound_manifest_state_conflict"


class DuplicateOutboundManifestFileError(ShipyardConflictError):
    code = "duplicate_outbound_manifest_file"


class OutboundManifestNoConflictError(ShipyardConflictError):
    code = "outbound_manifest_no_conflict"


class OutboundOrderNotFoundError(ShipyardNotFoundError):
    code = "outbound_order_not_found"


class OutboundTaskNotFoundError(ShipyardNotFoundError):
    code = "outbound_task_not_found"


class OutboundStateError(ShipyardStateError):
    code = "outbound_state_conflict"


class OutboundOrderNotLoadedError(ShipyardStateError):
    """The order is not (or is no longer) loaded, so there is nothing to void."""

    code = "outbound_order_not_loaded"


class OutboundValidationError(ShipyardValidationError):
    code = "outbound_validation_failed"
    status_code = 422


class OutboundTaskNotOutboundError(ShipyardStateError):
    code = "outbound_task_not_outbound"


class OutboundOrderLoadedError(ShipyardStateError):
    """D-32: a live loading confirmation must be voided before reversing."""

    code = "outbound_order_loaded"


class OutboundExceptionRoleError(ShipyardServiceError):
    """D-31: only a manager may release a pallet whose label is missing/damaged."""

    code = "exception_role_forbidden"
    status_code = 403


class OutboundExceptionEvidenceError(ShipyardValidationError):
    """The three photos (physical/area/note) do not prove this exception pallet."""

    code = "exception_evidence_invalid"
    status_code = 400


class OutboundReversalExistsError(ShipyardConflictError):
    code = "outbound_reversal_exists"


class OutboundOrderStateConflictError(ShipyardStateError):
    """D-27: only a LOADED order can take a ticket back into stock."""

    code = "outbound_order_state_conflict"


class OutboundReturnExistsError(ShipyardConflictError):
    """The same ticket was already returned on this outbound order."""

    code = "outbound_return_exists"


class OutboundReturnKeyReuseError(ShipyardConflictError):
    """An idempotency key was reused for a different ticket on the same order."""

    code = "outbound_return_key_conflict"


class OutboundTaskConflictError(ShipyardConflictError):
    """D-33: a ticket already has live work, so it cannot take a second task."""

    code = "outbound_task_conflict"


class OutboundReversalNotFoundError(ShipyardNotFoundError):
    code = "outbound_reversal_not_found"


class OutboundReversalNotActiveError(ShipyardStateError):
    code = "reversal_not_active"


class OcrUnavailableError(ShipyardServiceError):
    code = "ocr_unavailable"
    status_code = 503


class OcrProviderError(ShipyardServiceError):
    code = "ocr_provider_error"
    status_code = 502


class LabelRecognitionNotFoundError(ShipyardNotFoundError):
    code = "label_recognition_not_found"


class AcceptanceSheetNotFoundError(ShipyardNotFoundError):
    code = "acceptance_sheet_not_found"


class BinNotFoundError(ShipyardNotFoundError):
    code = "bin_not_found"


class BinInactiveError(ShipyardConflictError):
    code = "bin_inactive"


class TicketMoveNotAllowedError(ShipyardStateError):
    code = "ticket_move_not_allowed"


class TicketMoveNoopError(ShipyardConflictError):
    code = "ticket_move_noop"


class DuplicateAcceptanceSheetError(ShipyardConflictError):
    code = "duplicate_acceptance_sheet"


class ZoneNotFoundError(ShipyardNotFoundError):
    code = "zone_not_found"


class ShipyardCountNotFoundError(ShipyardNotFoundError):
    code = "shipyard_count_not_found"


class CountNotEditableError(ShipyardStateError):
    code = "count_not_editable"


class CountStateConflictError(ShipyardStateError):
    code = "count_state_conflict"


class CountLinesIncompleteError(ShipyardStateError):
    code = "count_lines_incomplete"


class CountWouldGoNegativeError(ShipyardStateError):
    code = "count_would_go_negative"


class InvalidCountLineError(ShipyardValidationError):
    code = "invalid_count_line"


class ReceiptExceptionNotFoundError(ShipyardNotFoundError):
    code = "receipt_exception_not_found"


class ReceiptExceptionStateError(ShipyardStateError):
    code = "receipt_exception_state_conflict"


class ReceiptExceptionLineNotFoundError(ShipyardNotFoundError):
    """The line does not belong to this exception (or does not exist)."""

    code = "receipt_exception_line_not_found"


class ReceiptExceptionLineQuantityError(ShipyardValidationError):
    """D-37: accepted + rejected must fit inside the planned quantity."""

    code = "receipt_exception_line_quantity_invalid"
    status_code = 400


class QuarantineZoneMissingError(ShipyardConflictError):
    """D-38: no `QUARANTINE` zone with a bin exists in this warehouse.

    Deliberately not a 422/500 and deliberately without a hidden fallback bin:
    quarantine is a physical place, so an unconfigured warehouse must be fixed
    in the area configuration instead of parking bad stock somewhere random.
    """

    code = "quarantine_zone_missing"


class QuarantineWouldEmptyTicketError(ShipyardValidationError):
    """Splitting this quantity off would leave nothing on the source ticket."""

    code = "quarantine_would_empty_ticket"
    status_code = 400


class QuarantineQuantityError(ShipyardValidationError):
    """The quantity to quarantine is not a positive slice of the on-hand stock."""

    code = "quarantine_quantity_invalid"
    status_code = 400


class QuarantineStateError(ShipyardStateError):
    """Only a `QUARANTINED` ticket can be released from quarantine."""

    code = "quarantine_state_conflict"


class QuarantineReleaseBinError(ShipyardValidationError):
    """The PASS exit needs an active, non-quarantine bin of the same warehouse."""

    code = "quarantine_release_bin_invalid"
    status_code = 400


class QuarantineReleaseBinNotFoundError(ShipyardNotFoundError):
    code = "quarantine_release_bin_not_found"
