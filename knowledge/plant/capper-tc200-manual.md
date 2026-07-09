# TC-200 Torque Capper — Operations & Maintenance Manual (Line 1)

Equipment: `capper` · Asset: Line 1 / Capping · OEM: SimCorp Closure Tech
Rated speed: 600 caps/min

## Application torque

| Parameter | Spec | Notes |
|---|---|---|
| Cap torque | **1.8 ± 0.2 Nm** | 28 mm PCO closures |
| Torque spike | > 4.0 Nm | indicates a jammed cap chute or cross-thread |

Repeated torque spikes with the turret stopped = **cap jam**. The line
backs up (accumulation rises toward 96%) and discharge stops. Clearing SOP:
lockout, open guard 3, clear the chute, verify pick-off star alignment,
reset, restart. Typical clearing time 4–8 min — log the andon reason as
"Jam" so OEE availability attributes correctly.

## Vibration limits (ISO 10816 class II, bearing housing)

| Zone | RMS velocity | Meaning |
|---|---|---|
| A (new) | < 1.8 mm/s | commissioning state |
| B (acceptable) | < 2.8 mm/s | unrestricted operation |
| C (unsatisfactory) | 2.8–7.1 mm/s | plan bearing replacement |
| D (unacceptable) | ≥ 7.1 mm/s | imminent failure — stop |

A slow climb from ~1.8 toward 8 mm/s over hours/days is the signature of
**bearing wear** on the turret spindle (bearing 6205-2Z, qty 4). The
`vibration-watch` anomaly workflow and the asset health score both track
this; health below 50/100 raises a PdM alarm. Replace bearings during the
next planned stop once Zone C is confirmed; motor temp typically rises
5–10 °C in parallel.

## Motor

Nominal winding temperature 62 °C; warning 78 °C; trip 90 °C.

## Maintenance schedule

- 250 h: chute alignment check, torque calibration against master gauge
- 4000 h: spindle bearing set (6205-2Z ×4), drive belt
- Torque head rebuild kit: TC200-RB03 every 12000 h
