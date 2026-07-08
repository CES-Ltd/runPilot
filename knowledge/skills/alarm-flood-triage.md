---
name: alarm-flood-triage
description: Prioritize and root-cause a burst of simultaneous alarms
---

## When to use
Many alarms are active at once and the operator needs to know what matters.

## Procedure
1. Call `list_alarms` with `state=active` and a generous limit. Group by
   device_id and severity.
2. Safety category first, then critical/high severity. Ignore info-level
   ai_advisory entries during a flood.
3. Look for a common upstream cause: many alarms on one device usually mean
   the device (or its network link) failed, not twenty real process problems.
   Check the oldest alarm in the burst — floods usually cascade from it.
4. Call `explain_anomaly` on the tag behind the oldest high-severity alarm to
   see if the process value really moved or the sensor went bad
   (quality-based alarms with flat-lined values = instrumentation).
5. Propose acknowledging only alarms the operator has visually confirmed as
   understood — never blanket-acknowledge safety alarms.

## Report
A short ranked list: root-cause candidate first, then genuinely independent
alarms, then the cascade that can be acknowledged after confirmation.
