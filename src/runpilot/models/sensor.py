"""Sensor taxonomy — 9 categories with per-type metadata."""

from __future__ import annotations

from datetime import date
from enum import Enum

from pydantic import BaseModel


class SensorCategory(str, Enum):
    temperature = "temperature"
    pressure = "pressure"
    vibration = "vibration"
    flow = "flow"
    level = "level"
    proximity = "proximity"
    power = "power"
    environmental = "environmental"
    vision = "vision"


class Thresholds(BaseModel):
    warning_high: float | None = None
    warning_low: float | None = None
    alarm_high: float | None = None
    alarm_low: float | None = None
    rate_of_change_limit: float | None = None


class SensorMeta(BaseModel):
    category: SensorCategory
    unit: str
    range_min: float | None = None
    range_max: float | None = None
    precision: float | None = None
    calibration_date: date | None = None
    next_calibration_date: date | None = None
    thresholds: Thresholds = Thresholds()
