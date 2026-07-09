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


class TagClass(str, Enum):
    """Semantic role of a bound tag — what the KPI/UNS layers key off."""

    run_state = "run_state"
    good_count = "good_count"
    reject_count = "reject_count"
    energy_kwh = "energy_kwh"
    power_kw = "power_kw"
    quality_measurement = "quality_measurement"
    temperature = "temperature"
    vibration = "vibration"
    speed = "speed"
    pressure = "pressure"
    level = "level"
    other = "other"


class TagBinding(BaseModel):
    """Maps a device tag onto the asset model with a semantic class."""

    asset_id: str
    device_id: str
    tag_name: str
    tag_class: TagClass = TagClass.other
    params: dict[str, Any] = Field(default_factory=dict)  # e.g. usl/lsl
