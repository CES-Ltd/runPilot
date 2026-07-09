# FS-600 Rotary Filler — Operations & Maintenance Manual (Line 1)

Equipment: `filler` · Asset: Line 1 / Filling · OEM: SimCorp Filling Systems
Rated speed: 600 bottles/min (matches line ideal rate)

## Servo axes (X/Y cam-follower system)

The filling head carriage runs a two-axis servo profile synchronized to the
carousel. Healthy motion:

| Parameter | Spec | Alarm |
|---|---|---|
| X-axis velocity | ±420 mm/s sinusoidal, 6.0 s period | jitter > ±40 mm/s superimposed |
| Y-axis velocity | ±300 mm/s sinusoidal, 8.0 s period (90° phase lead) | jitter > ±40 mm/s superimposed |
| Combined axis speed (√(vx²+vy²)) | ≤ 520 mm/s peak | sustained > 560 mm/s |

High-frequency jitter (~1 Hz ripple) on either axis indicates **servo tuning
drift or coupling wear**. Action: inspect the flexible coupling and re-run
autotune. If jitter exceeds ±120 mm/s, stop the line — risk of fill-height
scatter and glass breakage. The `servo-health` workflow derives combined
axis speed and raises an anomaly alarm on deviation.

## Drive motor

| Parameter | Nominal | Warning | Trip |
|---|---|---|---|
| Current | 24 A | 28 A | 32 A |
| Voltage | 400 V ±5% | — | — |
| Speed | 1450 rpm | — | — |
| Torque | 85 Nm | 100 Nm | 110 Nm |
| Winding temperature | 68 °C | **85 °C** | 95 °C |
| Vibration (housing) | 2.2 mm/s RMS | 4.5 mm/s | 7.1 mm/s |

Overheating above 85 °C usually means blocked cooling fins or a failing
fan; current rises in tandem. Shut down at 95 °C — rewind costs exceed
€12k. Temperature alarms are raised by the `temp-monitor` workflow
(5-sample rolling average, hi=85).

## Filling quality

- Fill volume specification: **500 ml ± 3 ml** (USL 503 / LSL 497).
- Cpk target ≥ 1.33. A slow downward mean drift is the classic symptom of
  a worn dosing valve seal — replace seals (kit FS600-SK21) when the SPC
  workflow flags Cpk < 1.33 or mean < 498 ml.
- Bowl level must stay 55–75%; below 40% causes underfills at speed.

## Maintenance schedule

- 500 h: grease carousel bearings (NLGI-2), inspect servo couplings
- 2000 h: dosing valve seal kit, servo autotune, vibration baseline
- 8000 h: main drive bearing replacement (6310-2RS)

## Troubleshooting quick table

| Symptom | Likely cause | Action |
|---|---|---|
| Axis velocity jitter, rising vibration | coupling wear / servo detune | autotune; replace coupling |
| Motor temp ramp + current rise | cooling failure | clean fins, check fan |
| Fill volume mean drift down | dosing valve seal | replace seal kit |
| Bowl level oscillation | supply valve hunting | retune PID on supply |
