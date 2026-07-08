---
name: diagnose-motor-vibration
description: Triage rising vibration on motors/pumps using RunPilot trend data
---

## When to use
An operator reports vibration, or a vibration tag shows an anomaly/alarm.

## Procedure
1. Call `query_timeseries` on the vibration tag for the last 24h and the last
   7 days. Compare the mean and max — is the rise gradual (wear) or a step
   change (impact, mounting, coupling)?
2. Call `explain_anomaly` on the tag to confirm the latest value is
   statistically abnormal, not sensor noise.
3. Check correlated tags on the same equipment (`get_asset_tree` to find
   them): bearing temperature, motor current, speed. Vibration + temperature
   rising together points to bearing wear; vibration alone at fixed speed
   points to imbalance or misalignment.
4. ISO 10816 zone guidance for medium machines (15–75 kW), RMS velocity:
   - Zone A (new): < 1.4 mm/s
   - Zone B (acceptable): 1.4–2.8 mm/s
   - Zone C (short-term only): 2.8–7.1 mm/s — plan maintenance
   - Zone D (damage likely): > 7.1 mm/s — recommend stopping
5. Call `get_production_summary` to check recent downtime on the line —
   repeated unplanned stops of the same equipment support a mechanical cause.
6. Call `search_knowledge` for the equipment's manual section on vibration
   limits and lubrication intervals.

## Report
State the zone, the trend shape (step vs drift), correlated signals, and one
concrete recommended action with urgency.
