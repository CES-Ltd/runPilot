"""Scenario-driven demo simulator — publishes a realistic factory line onto
the NATS bus so the whole product (pipeline → workflows → alarms → SSE →
dashboards → AI) can be demoed with no PLC or protocol server.

Readings enter at raw.> exactly where a driver would publish them, for the
device "sim-modbus" from config/runpilot.local.yaml.

Scenarios (pick one, default `demo`):
  normal         all tags nominal with mild noise
  overheating    motor_temp ramps past the 85 °C alarm threshold
  bearing-wear   vibration slowly climbs (predictive-maintenance / anomaly)
  downtime       line stops periodically (OEE availability hit)
  energy-spike   motor_power spikes (energy optimization)
  quality-drift  fill_volume drifts out of the 500±3 ml spec (SPC/quality)
  demo           a cycling tour through the above — best for a walkthrough

Usage:
  uv run python scripts/sim_feed.py [scenario] [nats://host:4222]
  uv run python scripts/sim_feed.py --list
  uv run python scripts/sim_feed.py --check      # self-check, no NATS
"""

from __future__ import annotations

import asyncio
import itertools
import math
import random
import sys

DEVICE = "sim-modbus"

# tag -> (baseline value, unit); noise/scenario overrides ride on top
BASELINE: dict[str, tuple[float, str]] = {
    "motor_temp": (72.0, "celsius"),
    "conveyor_speed": (120.0, "mm/s"),
    "motor_vibration": (2.5, "mm/s"),
    "motor_power": (15.0, "kW"),
    "air_pressure": (6.2, "bar"),
    "fill_volume": (500.0, "ml"),
    "run_state": (1.0, ""),
}
_NOISE = {  # per-tag gentle noise amplitude
    "motor_temp": 0.4, "conveyor_speed": 3.0, "motor_vibration": 0.15,
    "motor_power": 0.6, "air_pressure": 0.05, "fill_volume": 1.0,
    "run_state": 0.0,
}


def _n(amp: float) -> float:
    return random.uniform(-amp, amp)


# ── Scenarios: (t seconds) -> {tag: instantaneous override} ──────────

def normal(t: int) -> dict[str, float]:
    return {}


def overheating(t: int) -> dict[str, float]:
    ramp = min(t, 180) / 180  # 72 → 98 over 3 min, then hold hot
    return {
        "motor_temp": 72 + ramp * 26 + 1.5 * math.sin(t / 5),
        "motor_vibration": 2.5 + ramp * 3,
        "motor_power": 15 + ramp * 6,
    }


def bearing_wear(t: int) -> dict[str, float]:
    climb = min(t, 300) / 300  # 2.5 → 9 mm/s, noise grows too
    return {
        "motor_vibration": 2.5 + climb * 6.5 + _n(0.3 + climb),
        "motor_temp": 72 + climb * 8,
    }


def downtime(t: int) -> dict[str, float]:
    # runs, stops for a 60 s window every 3 min, then recovers
    if 60 <= t % 180 < 120:
        return {
            "run_state": 0, "conveyor_speed": 0.0,
            "motor_power": 1.5, "motor_vibration": 0.3,
        }
    return {}


def energy_spike(t: int) -> dict[str, float]:
    spike = 25.0 if (t % 30) < 4 else 0.0
    return {"motor_power": 15 + spike}


def quality_drift(t: int) -> dict[str, float]:
    mean = 500 - min(t, 240) / 240 * 8  # 500 → 492 (spec 500 ± 3)
    return {"fill_volume": mean + _n(1.2)}


def demo(t: int) -> dict[str, float]:
    # cycle every 2 min through spikes → overheat → downtime → bearing wear
    seg = (t // 120) % 4
    tt = t % 120
    return [energy_spike, overheating,
            lambda x: downtime(x + 60), bearing_wear][seg](tt)


SCENARIOS = {
    "normal": normal, "overheating": overheating, "bearing-wear": bearing_wear,
    "downtime": downtime, "energy-spike": energy_spike,
    "quality-drift": quality_drift, "demo": demo,
}


def sample(scenario: str, t: int) -> dict[str, tuple[float, str]]:
    """Instantaneous tag values = baseline + noise, with scenario overrides."""
    override = SCENARIOS[scenario](t)
    out: dict[str, tuple[float, str]] = {}
    for tag, (base, unit) in BASELINE.items():
        val = override[tag] if tag in override else base + _n(_NOISE[tag])
        out[tag] = (val, unit)
    return out


# ── Publisher ────────────────────────────────────────────────────────

async def main(scenario: str, url: str) -> None:
    from runpilot.drivers.base import Quality, TagReading
    from runpilot.pipeline.bus import NATSBus

    seq = itertools.count(1)

    def reading(tag: str, value: float, unit: str) -> TagReading:
        return TagReading.now(
            tag_id=tag, value=round(value, 2), raw_value=round(value, 2),
            quality=Quality.GOOD, unit=unit, data_type="float32",
            device_id=DEVICE, sequence=next(seq),
        )

    bus = NATSBus(url)
    await bus.connect()
    print(f"feeding '{scenario}' → {DEVICE} @ {url} (Ctrl-C to stop)")
    good = reject = 0.0
    t = 0
    try:
        while True:
            values = sample(scenario, t)
            for tag, (val, unit) in values.items():
                await bus.publish_reading("raw", reading(tag, val, unit))
            # accumulate production counters from live speed + run state
            if values["run_state"][0] >= 0.5:
                rate = values["conveyor_speed"][0] / 60.0  # units this second
                good += rate * 0.98
                reject += rate * 0.02
            await bus.publish_reading("raw", reading("good_count", good, "units"))
            await bus.publish_reading("raw", reading("reject_count", reject, "units"))
            t += 1
            await asyncio.sleep(1)
    finally:
        await bus.disconnect()


def _selfcheck() -> None:
    # overheating must cross the 85 °C alarm threshold
    assert sample("overheating", 180)["motor_temp"][0] > 85
    # bearing wear escalates vibration well above baseline
    assert sample("bearing-wear", 300)["motor_vibration"][0] > 7
    # downtime stops the line inside its window, runs outside it
    assert sample("downtime", 90)["run_state"][0] == 0
    assert sample("downtime", 10)["run_state"][0] == 1
    # quality drift leaves the 500±3 spec
    assert sample("quality-drift", 240)["fill_volume"][0] < 497
    # demo tour always yields every tag
    assert set(sample("demo", 250)) == set(BASELINE)
    print("sim_feed self-check OK")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--list" in args:
        print("scenarios:", ", ".join(SCENARIOS))
    elif "--check" in args:
        _selfcheck()
    else:
        first = args[0] if args else None
        if first and first not in SCENARIOS and not first.startswith("nats://"):
            print(f"unknown scenario {first!r}; use --list", file=sys.stderr)
            sys.exit(1)
        scenario = next((a for a in args if a in SCENARIOS), "demo")
        nats_url = next((a for a in args if a.startswith("nats://")),
                        "nats://127.0.0.1:4222")
        asyncio.run(main(scenario, nats_url))
