"""Alarm model with state machine."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, model_validator


class AlarmState(str, Enum):
    active = "active"
    acknowledged = "acknowledged"
    cleared = "cleared"


class AlarmSeverity(str, Enum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"
    info = "info"


class AlarmCategory(str, Enum):
    process = "process"
    equipment = "equipment"
    safety = "safety"
    quality = "quality"
    ai_advisory = "ai_advisory"
    anomaly = "anomaly"
    energy = "energy"
    health = "health"


VALID_TRANSITIONS: dict[AlarmState, set[AlarmState]] = {
    # active → cleared directly = auto-clear on return-to-normal (ISA-18.2
    # lite: an unacknowledged alarm may clear itself when the cause passes)
    AlarmState.active: {AlarmState.acknowledged, AlarmState.cleared},
    AlarmState.acknowledged: {AlarmState.cleared},
    AlarmState.cleared: set(),
}


class Alarm(BaseModel):
    id: str
    tag_id: str
    device_id: str
    severity: AlarmSeverity
    category: AlarmCategory
    message: str
    trigger_value: float
    threshold: float
    state: AlarmState = AlarmState.active
    created_at: datetime | None = None
    acknowledged_at: datetime | None = None
    cleared_at: datetime | None = None

    @model_validator(mode="after")
    def set_created(self) -> Alarm:
        if self.created_at is None:
            self.created_at = datetime.now(timezone.utc)
        return self

    def transition(self, new_state: AlarmState) -> None:
        if new_state not in VALID_TRANSITIONS[self.state]:
            raise ValueError(
                f"Invalid transition: {self.state.value} → {new_state.value}"
            )
        now = datetime.now(timezone.utc)
        if new_state == AlarmState.acknowledged:
            self.acknowledged_at = now
        elif new_state == AlarmState.cleared:
            self.cleared_at = now
        self.state = new_state
