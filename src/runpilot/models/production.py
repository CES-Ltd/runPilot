"""Production data models — runs, downtime, shifts, OEE."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, field_validator


class DowntimeCategory(str, Enum):
    planned = "planned"
    unplanned = "unplanned"


def _ensure_tz(v: datetime) -> datetime:
    if v.tzinfo is None:
        return v.replace(tzinfo=timezone.utc)
    return v


class Shift(BaseModel):
    id: str
    name: str
    start_time: datetime
    end_time: datetime

    @field_validator("start_time", "end_time", mode="before")
    @classmethod
    def _tz(cls, v: datetime) -> datetime:
        return _ensure_tz(v) if isinstance(v, datetime) else v


class DowntimeEvent(BaseModel):
    id: str
    equipment_id: str
    start_time: datetime
    end_time: datetime | None = None
    category: DowntimeCategory
    subcategory: str = ""
    reason: str = ""
    shift_id: str | None = None

    @field_validator("start_time", "end_time", mode="before")
    @classmethod
    def _tz(cls, v: datetime | None) -> datetime | None:
        return _ensure_tz(v) if isinstance(v, datetime) else v


class ProductionRun(BaseModel):
    id: str
    line_id: str
    product: str
    start_time: datetime
    end_time: datetime | None = None

    @field_validator("start_time", "end_time", mode="before")
    @classmethod
    def _tz(cls, v: datetime | None) -> datetime | None:
        return _ensure_tz(v) if isinstance(v, datetime) else v
    target_count: int = 0
    good_count: int = 0
    reject_count: int = 0
    planned_downtime_s: float = 0.0
    unplanned_downtime_s: float = 0.0

    def oee(self) -> dict[str, float]:
        """Compute OEE components. Returns availability, performance, quality, oee."""
        if not self.end_time or self.target_count == 0:
            return {
                "availability": 0.0,
                "performance": 0.0,
                "quality": 0.0,
                "oee": 0.0,
            }
        total_s = (self.end_time - self.start_time).total_seconds()
        if total_s <= 0:
            return {
                "availability": 0.0,
                "performance": 0.0,
                "quality": 0.0,
                "oee": 0.0,
            }
        planned_prod_s = total_s - self.planned_downtime_s
        if planned_prod_s <= 0:
            return {
                "availability": 0.0,
                "performance": 0.0,
                "quality": 0.0,
                "oee": 0.0,
            }
        run_s = planned_prod_s - self.unplanned_downtime_s
        availability = max(0.0, run_s / planned_prod_s)
        total_produced = self.good_count + self.reject_count
        performance = min(1.0, total_produced / self.target_count)
        quality = (
            self.good_count / total_produced if total_produced > 0 else 0.0
        )
        return {
            "availability": round(availability, 4),
            "performance": round(performance, 4),
            "quality": round(quality, 4),
            "oee": round(availability * performance * quality, 4),
        }
