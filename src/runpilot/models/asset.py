"""ISA-95 aligned asset hierarchy."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class AssetType(str, Enum):
    plant = "plant"
    area = "area"
    line = "line"
    station = "station"
    equipment = "equipment"
    sensor = "sensor"


ISA95_LEVEL = {
    AssetType.plant: 0,
    AssetType.area: 1,
    AssetType.line: 2,
    AssetType.station: 3,
    AssetType.equipment: 4,
    AssetType.sensor: 5,
}


class Criticality(str, Enum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"


class Status(str, Enum):
    active = "active"
    inactive = "inactive"
    maintenance = "maintenance"


class Asset(BaseModel):
    id: str
    parent_id: str | None = None
    asset_type: AssetType
    name: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    criticality: Criticality = Criticality.medium
    status: Status = Status.active
    config_hash: str | None = None

    @property
    def isa95_level(self) -> int:
        return ISA95_LEVEL[self.asset_type]
