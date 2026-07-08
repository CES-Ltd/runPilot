---
name: oee-analysis
description: Compute and explain OEE (availability x performance x quality) for a line
---

## When to use
Someone asks "how is the line doing", "what's our OEE", or wants a shift/day
production summary.

## Procedure
1. Call `get_production_summary` with `since_iso` covering the requested
   period (shift start, last 24h, etc.) and the line's equipment_id.
2. Compute the three factors:
   - **Availability** = run time / planned time. Planned time = period minus
     planned downtime; run time also subtracts unplanned downtime.
   - **Performance** = actual count / target count for the run time.
   - **Quality** = good count / (good + reject).
   OEE = availability × performance × quality.
3. World-class is ~85%; 60% is typical; below 40% needs attention. Never
   present OEE without naming the dominant loss factor.
4. Use the downtime-by-category breakdown to name the top loss driver
   (changeover, breakdown, starve/block, quality).

## Report
Give OEE as a percentage with the three factors, name the biggest loss
bucket, and quantify what fixing it would recover (e.g. "12% of planned time
lost to unplanned stops on the filler").
