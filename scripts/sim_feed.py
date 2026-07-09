"""Plant digital-twin demo feed — a simulated high-speed bottling line
(~600 bpm) published live onto the NATS bus, so the whole product demos
with no PLC: 5 devices, 39 tags, servo axes, utilities/electrical segment,
production counters, and fault scenarios targeting specific assets.

Readings enter at raw.> exactly where drivers publish, for the devices
declared in config/runpilot.local.yaml. Run scripts/seed_demo.py first to
backfill 24 h of matching history + the ISA-95 asset tree.

Scenarios (default `demo` = 14-min cycling tour of all faults):
  normal            nominal with noise
  overheating       filler motor temp ramps past 85 C (alarm)
  bearing-wear      capper vibration climbs (anomaly / PdM)
  downtime          whole line stops 60 s every 3 min (OEE hit)
  energy-spike      compressor/panel spikes, power factor dips (energy)
  quality-drift     fill volume drifts out of 500±3 ml (SPC)
  capper-jam        capper stops, line backs up (andon / stall)
  servo-degradation x/y axis velocity jitter (derived-KPI anomaly)

Usage:
  uv run python scripts/sim_feed.py [scenario] [nats://host:4222]
                                    [--duration N] [--counts GOOD REJECT]
  uv run python scripts/sim_feed.py --list | --check
"""

from __future__ import annotations

import asyncio
import itertools
import math
import random
import sys

# ── Plant model: device -> tag -> baseline/noise/unit (+ optional wave) ──
# wave = (amplitude, period_s, phase) rides on top of base for servo axes.
PLANT: dict[str, dict[str, dict]] = {
    "line-plc": {
        "line_speed":       {"base": 600.0, "noise": 8.0, "unit": "bpm"},
        "infeed_speed":     {"base": 30.0,  "noise": 0.5, "unit": "m/min"},
        "discharge_speed":  {"base": 32.0,  "noise": 0.5, "unit": "m/min"},
        "accumulation_pct": {"base": 35.0,  "noise": 4.0, "unit": "%"},
        "labeler_speed":    {"base": 600.0, "noise": 9.0, "unit": "ppm"},
        "packer_speed":     {"base": 50.0,  "noise": 1.0, "unit": "cpm"},
        "line_run_state":   {"base": 1.0,   "noise": 0.0, "unit": ""},
    },
    "filler": {
        "x_axis_velocity": {"base": 0.0, "noise": 6.0, "unit": "mm/s",
                            "wave": (420.0, 6.0, 0.0)},
        "y_axis_velocity": {"base": 0.0, "noise": 6.0, "unit": "mm/s",
                            "wave": (300.0, 8.0, 0.25)},
        "filler_motor_current": {"base": 24.0,   "noise": 0.5,  "unit": "A"},
        "filler_motor_voltage": {"base": 400.0,  "noise": 2.0,  "unit": "V"},
        "filler_motor_rpm":     {"base": 1450.0, "noise": 12.0, "unit": "rpm"},
        "filler_motor_torque":  {"base": 85.0,   "noise": 2.0,  "unit": "Nm"},
        "filler_motor_temp":    {"base": 68.0,   "noise": 0.4,  "unit": "celsius"},
        "filler_vibration":     {"base": 2.2,    "noise": 0.15, "unit": "mm/s"},
        "fill_volume":          {"base": 500.0,  "noise": 0.8,  "unit": "ml"},
        "bowl_level":           {"base": 65.0,   "noise": 2.0,  "unit": "%"},
    },
    "capper": {
        "cap_torque":        {"base": 1.8,   "noise": 0.08, "unit": "Nm"},
        "capper_motor_temp": {"base": 62.0,  "noise": 0.4,  "unit": "celsius"},
        "capper_vibration":  {"base": 1.8,   "noise": 0.12, "unit": "mm/s"},
        "capper_speed":      {"base": 600.0, "noise": 8.0,  "unit": "cpm"},
        "capper_run_state":  {"base": 1.0,   "noise": 0.0,  "unit": ""},
    },
    "utilities-elec": {
        "incomer_voltage":    {"base": 415.0, "noise": 1.5,   "unit": "V"},
        "incomer_current":    {"base": 262.0, "noise": 4.0,   "unit": "A"},
        "power_factor":       {"base": 0.92,  "noise": 0.005, "unit": ""},
        "grid_frequency":     {"base": 50.0,  "noise": 0.02,  "unit": "Hz"},
        "panel_filling_kw":   {"base": 52.0,  "noise": 1.2,   "unit": "kW"},
        "panel_packaging_kw": {"base": 28.0,  "noise": 0.8,   "unit": "kW"},
        "panel_utilities_kw": {"base": 38.0,  "noise": 1.0,   "unit": "kW"},
        "hvac_kw":            {"base": 24.0,  "noise": 0.7,   "unit": "kW"},
    },
    "compressor": {
        "discharge_pressure": {"base": 7.0,  "noise": 0.06, "unit": "bar"},
        "comp_motor_current": {"base": 56.0, "noise": 0.8,  "unit": "A"},
        "comp_motor_temp":    {"base": 74.0, "noise": 0.5,  "unit": "celsius"},
        "air_flow":           {"base": 12.5, "noise": 0.3,  "unit": "Nm3/min"},
        "oil_temp":           {"base": 58.0, "noise": 0.4,  "unit": "celsius"},
        "comp_load_state":    {"base": 1.0,  "noise": 0.0,  "unit": ""},
    },
}

REJECT_FRACTION_NORMAL = 0.015
REJECT_FRACTION_DRIFT = 0.06


def _n(amp: float) -> float:
    return random.uniform(-amp, amp)


def _stopped_line() -> dict[str, float]:
    return {
        "line-plc.line_run_state": 0.0, "line-plc.line_speed": 0.0,
        "line-plc.infeed_speed": 0.0, "line-plc.discharge_speed": 0.0,
        "line-plc.labeler_speed": 0.0, "line-plc.packer_speed": 0.0,
        "filler.x_axis_velocity": 0.0, "filler.y_axis_velocity": 0.0,
        "capper.capper_speed": 0.0, "capper.capper_run_state": 0.0,
        "utilities-elec.panel_filling_kw": 14.0,
        "utilities-elec.panel_packaging_kw": 8.0,
        "utilities-elec.incomer_current": 110.0,
    }


# ── Scenarios: (t seconds) -> {"device.tag": override} ──────────────

def normal(t: int) -> dict[str, float]:
    return {}


def overheating(t: int) -> dict[str, float]:
    ramp = min(t, 180) / 180  # 68 -> 96 C over 3 min, then hold hot
    return {
        "filler.filler_motor_temp": 68 + ramp * 28 + 1.5 * math.sin(t / 5),
        "filler.filler_motor_current": 24 + ramp * 5,
        "filler.filler_vibration": 2.2 + ramp * 2,
        "utilities-elec.panel_filling_kw": 52 + ramp * 8,
    }


def bearing_wear(t: int) -> dict[str, float]:
    climb = min(t, 300) / 300  # 1.8 -> 8 mm/s over 5 min, noise grows
    return {
        "capper.capper_vibration": 1.8 + climb * 6.5 + _n(0.3 + climb),
        "capper.capper_motor_temp": 62 + climb * 8,
    }


def downtime(t: int) -> dict[str, float]:
    if 60 <= t % 180 < 120:  # 60 s stop every 3 min
        return _stopped_line()
    return {}


def energy_spike(t: int) -> dict[str, float]:
    if (t % 30) < 5:
        return {
            "compressor.comp_motor_current": 86.0,
            "utilities-elec.panel_utilities_kw": 60.0,
            "utilities-elec.power_factor": 0.78,
            "utilities-elec.incomer_current": 320.0,
        }
    return {}


def quality_drift(t: int) -> dict[str, float]:
    mean = 500 - min(t, 240) / 240 * 8  # 500 -> 492 (spec 500 +/- 3)
    return {"filler.fill_volume": mean + _n(1.2)}


def capper_jam(t: int) -> dict[str, float]:
    return {
        "capper.capper_run_state": 0.0, "capper.capper_speed": 0.0,
        "capper.cap_torque": 4.5 if t % 7 < 2 else 0.1,
        "line-plc.accumulation_pct": min(35 + t * 1.5, 96.0),
        "line-plc.discharge_speed": 0.0, "line-plc.packer_speed": 0.0,
        "line-plc.line_run_state": 0.0, "line-plc.line_speed": 0.0,
    }


def servo_degradation(t: int) -> dict[str, float]:
    ramp = min(t, 240) / 240
    jitter = (40 + ramp * 120) * math.sin(2 * math.pi * t / 0.9)
    base_x = 420 * math.sin(2 * math.pi * t / 6.0)
    base_y = 300 * math.sin(2 * math.pi * (t / 8.0 + 0.25))
    return {
        "filler.x_axis_velocity": base_x + jitter + _n(6),
        "filler.y_axis_velocity": base_y - jitter * 0.7 + _n(6),
        "filler.filler_vibration": 2.2 + ramp * 1.5,
    }


_TOUR = [energy_spike, overheating, capper_jam, servo_degradation,
         downtime, quality_drift, bearing_wear]


def demo(t: int) -> dict[str, float]:
    # 2 min per fault, 14-min loop
    return _TOUR[(t // 120) % len(_TOUR)](t % 120)


SCENARIOS = {
    "normal": normal, "overheating": overheating,
    "bearing-wear": bearing_wear, "downtime": downtime,
    "energy-spike": energy_spike, "quality-drift": quality_drift,
    "capper-jam": capper_jam, "servo-degradation": servo_degradation,
    "demo": demo,
}


def sample(scenario: str, t: int) -> dict[str, tuple[float, str]]:
    """Instant values for every (device, tag): baseline+wave+noise with
    scenario overrides. Keys are "device.tag"."""
    override = SCENARIOS[scenario](t)
    out: dict[str, tuple[float, str]] = {}
    for device, tags in PLANT.items():
        for tag, spec in tags.items():
            key = f"{device}.{tag}"
            if key in override:
                out[key] = (override[key], spec["unit"])
                continue
            val = spec["base"] + _n(spec["noise"])
            wave = spec.get("wave")
            if wave:
                amp, period, phase = wave
                val += amp * math.sin(2 * math.pi * (t / period + phase))
            out[key] = (val, spec["unit"])
    return out


def total_kw(values: dict[str, tuple[float, str]]) -> float:
    return sum(values[k][0] for k in (
        "utilities-elec.panel_filling_kw", "utilities-elec.panel_packaging_kw",
        "utilities-elec.panel_utilities_kw", "utilities-elec.hvac_kw",
    ))


def reject_fraction(scenario: str, t: int) -> float:
    if scenario == "quality-drift" or (
        scenario == "demo" and _TOUR[(t // 120) % len(_TOUR)] is quality_drift
    ):
        return REJECT_FRACTION_DRIFT
    return REJECT_FRACTION_NORMAL


# ── Publisher ────────────────────────────────────────────────────────

async def main(scenario: str, url: str, duration: float | None,
               counts: tuple[float, float]) -> None:
    from runpilot.drivers.base import Quality, TagReading
    from runpilot.pipeline.bus import NATSBus

    seq = itertools.count(1)

    def reading(device: str, tag: str, value: float, unit: str) -> TagReading:
        return TagReading.now(
            tag_id=tag, value=round(value, 3), raw_value=round(value, 3),
            quality=Quality.GOOD, unit=unit, data_type="float32",
            device_id=device, sequence=next(seq),
        )

    bus = NATSBus(url)
    await bus.connect()
    good, reject = counts
    energy = 0.0
    print(f"feeding '{scenario}' → {len(PLANT)} devices @ {url}"
          + (f" for {duration:.0f}s" if duration else " (Ctrl-C to stop)"))
    t = 0
    try:
        while duration is None or t < duration:
            values = sample(scenario, t)
            for key, (val, unit) in values.items():
                device, tag = key.split(".", 1)
                await bus.publish_reading("raw", reading(device, tag, val, unit))
            if values["line-plc.line_run_state"][0] >= 0.5:
                rate = values["line-plc.line_speed"][0] / 60.0  # units/s
                rf = reject_fraction(scenario, t)
                good += rate * (1 - rf)
                reject += rate * rf
            energy += total_kw(values) / 3600.0  # kWh this second
            await bus.publish_reading(
                "raw", reading("line-plc", "good_count", good, "units"))
            await bus.publish_reading(
                "raw", reading("line-plc", "reject_count", reject, "units"))
            await bus.publish_reading(
                "raw",
                reading("utilities-elec", "energy_total_kwh", energy, "kWh"))
            t += 1
            await asyncio.sleep(1)
        print(f"done after {t}s (good={good:.0f} reject={reject:.0f})")
    finally:
        await bus.disconnect()


def _selfcheck() -> None:
    all_keys = {f"{d}.{t}" for d, tags in PLANT.items() for t in tags}
    assert len(all_keys) == 36, len(all_keys)  # +counters+energy = 39 published
    for name in SCENARIOS:
        for t in (0, 90, 250, 500):
            assert set(sample(name, t)) == all_keys, (name, t)
    assert sample("overheating", 180)["filler.filler_motor_temp"][0] > 85
    assert sample("bearing-wear", 300)["capper.capper_vibration"][0] > 7
    assert sample("downtime", 90)["line-plc.line_run_state"][0] == 0
    assert sample("downtime", 10)["line-plc.line_run_state"][0] == 1
    assert sample("quality-drift", 240)["filler.fill_volume"][0] < 497
    jam = sample("capper-jam", 60)
    assert jam["capper.capper_run_state"][0] == 0
    assert jam["line-plc.accumulation_pct"][0] > 90
    spike = sample("energy-spike", 2)
    assert spike["utilities-elec.power_factor"][0] < 0.85
    # servo wave oscillates; degradation adds jitter beyond nominal wave
    x0 = sample("normal", 0)["filler.x_axis_velocity"][0]
    x1 = sample("normal", 1)["filler.x_axis_velocity"][0]
    assert abs(x1 - x0) > 12  # more than noise alone
    nominal = 420 * math.sin(2 * math.pi * 280 / 6.0)
    assert abs(
        sample("servo-degradation", 280)["filler.x_axis_velocity"][0] - nominal
    ) > 60
    # demo tour visits every fault fn across one 840 s cycle
    seen = {_TOUR[(t // 120) % len(_TOUR)].__name__ for t in range(0, 840, 120)}
    assert len(seen) == 7, seen
    print("sim_feed self-check OK —", len(all_keys) + 3, "tags")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--list" in args:
        print("scenarios:", ", ".join(SCENARIOS))
        sys.exit(0)
    if "--check" in args:
        _selfcheck()
        sys.exit(0)
    duration = None
    if "--duration" in args:
        i = args.index("--duration")
        duration = float(args[i + 1])
        del args[i:i + 2]
    counts = (0.0, 0.0)
    if "--counts" in args:
        i = args.index("--counts")
        counts = (float(args[i + 1]), float(args[i + 2]))
        del args[i:i + 3]
    first = args[0] if args else None
    if first and first not in SCENARIOS and not first.startswith("nats://"):
        print(f"unknown scenario {first!r}; use --list", file=sys.stderr)
        sys.exit(1)
    scenario = next((a for a in args if a in SCENARIOS), "demo")
    nats_url = next((a for a in args if a.startswith("nats://")),
                    "nats://127.0.0.1:4222")
    asyncio.run(main(scenario, nats_url, duration, counts))
