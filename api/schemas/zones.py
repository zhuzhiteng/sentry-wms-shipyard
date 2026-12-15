"""Zone request schemas."""

from typing import Optional

from pydantic import BaseModel, Field, field_validator

VALID_ZONE_TYPES = (
    "RECEIVING",
    "STORAGE",
    "PICKING",
    "STAGING",
    "SHIPPING",
    # D-38: the place rejected stock waits for quality control. Without this
    # value the 409 "create a quarantine zone first" hint would be impossible
    # to act on through the area configuration.
    "QUARANTINE",
)


class CreateZoneRequest(BaseModel):
    warehouse_id: int = Field(..., gt=0)
    zone_code: str = Field(..., min_length=1, max_length=32)
    zone_name: str = Field(..., min_length=1, max_length=128)
    zone_type: str = Field(..., min_length=1, max_length=32)

    @field_validator("zone_type")
    @classmethod
    def validate_zone_type(cls, v: str) -> str:
        if v not in VALID_ZONE_TYPES:
            raise ValueError(f"zone_type must be one of: {', '.join(VALID_ZONE_TYPES)}")
        return v


class UpdateZoneRequest(BaseModel):
    zone_code: Optional[str] = Field(None, min_length=1, max_length=32)
    zone_name: Optional[str] = Field(None, min_length=1, max_length=128)
    zone_type: Optional[str] = Field(None, min_length=1, max_length=32)
    is_active: Optional[bool] = None

    @field_validator("zone_type")
    @classmethod
    def validate_zone_type(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in VALID_ZONE_TYPES:
            raise ValueError(f"zone_type must be one of: {', '.join(VALID_ZONE_TYPES)}")
        return v
