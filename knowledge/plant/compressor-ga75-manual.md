# GA-75 Rotary Screw Compressor — Operations Manual (Utilities)

Equipment: `compressor` · Asset: Utilities / Compressed Air
Duty: 12.5 Nm³/min @ 7.0 bar, feeding Line 1 pneumatics

## Operating envelope

| Parameter | Nominal | Warning | Trip |
|---|---|---|---|
| Discharge pressure | 7.0 bar | < 6.2 bar (starves line) | < 5.5 / > 8.5 bar |
| Motor current | 56 A | 70 A | **80 A** |
| Motor temperature | 74 °C | 90 °C | 105 °C |
| Oil temperature | 58 °C | 65 °C | 70 °C |
| Air flow | 12.5 Nm³/min | — | — |

Current spikes to ~86 A with power factor sag on the utilities incomer are
the classic **unloader valve fault** signature — the machine slams between
load/unload. Each spike wastes ≈0.4 kWh and drags plant power factor below
0.85 (tariff penalty). Action: inspect the unloader/inlet valve and the
minimum-pressure valve; typical fix < 2 h.

Low discharge pressure below 6.2 bar causes capper pick-off misfeeds on
Line 1 (shows up as torque spikes) — check for leaks (ultrasonic survey)
before blaming the capper.

## Energy notes

- Baseline consumption ≈ 38 kW via the utilities panel at nominal duty.
- 1 bar overpressure ≈ +7% energy — keep setpoint at 7.0 bar, not 8.
- The energy app baselines hour-of-day consumption and alarms on >30%
  overspend; investigate unloader faults and leak load first.

## Maintenance

- 4000 h: oil + separator element; 8000 h: airend inspection
- Oil temp > 65 °C persistently → cooler matrix cleaning
