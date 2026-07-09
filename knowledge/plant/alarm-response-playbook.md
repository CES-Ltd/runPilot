# Alarm Response Playbook — Line 1 & Utilities

How to react to RunPilot alarms, by category and severity. Alarms auto-
clear when the condition returns to normal; acknowledged state and shelving
are for operator workflow, escalation bumps unacked high alarms after
15 minutes.

## Severity ladder

| Severity | Response time | Who |
|---|---|---|
| info | next round | operator log only |
| low / medium | within shift | line operator |
| high | 15 min (auto-escalates after) | shift lead |
| critical | immediate | shift lead + maintenance on-call |

## By alarm source

### Temperature (filler/capper/compressor motors)
Warning thresholds per equipment manual (filler 85 °C, capper 78 °C,
compressor 90 °C). Check cooling first (fins, fans, ambient), then load.
Never shelve a temperature alarm above warning for more than 1 h.

### Vibration / anomaly / health score
Health score bands: **≥ 80 good · 50–79 watch · < 50 critical (PdM alarm)**.
Rising vibration → consult ISO zones in the equipment manual; plan bearing
work at Zone C. Ask the AI assistant "diagnose vibration on <asset>" — it
runs the motor-vibration skill with live stats.

### SPC / quality (fill volume)
Cpk < 1.33 or mean drift: sample 5 bottles, verify on the bench scale,
then follow the dosing-valve SOP. Quality alarms auto-clear once the
process re-centers.

### Energy / power factor
Overspend vs hour-of-day baseline or pf < 0.85: check compressor unloader,
capacitor bank stages, and anything left running while the line is down.

### Production stall
Line speed 0 with run_state 1 = drive fault or E-stop chain; run_state 0
without an andon reason = log the reason immediately (OEE attribution).

## Shelving etiquette

Shelve only nuisance alarms with a known, scheduled fix (max 8 h), and note
the work order in the andon/shift log. Escalation skips shelved alarms.
