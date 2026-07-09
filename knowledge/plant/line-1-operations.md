# Line 1 (High-Speed Bottling) — Operations Guide

Asset path: Plant / Production / Line 1 · PLC: `line-plc`
Product: 500 ml PET water · Ideal rate: **600 bottles/min**

## Line layout & flow

Infeed (30 m/min) → rinser → **FS-600 filler** → **TC-200 capper** →
labeler (600 ppm) → accumulation table → packer (50 cases/min, 12/case)
→ discharge (32 m/min).

## Accumulation logic

The accumulation table buffers between capper and packer. Normal 30–40%.
- **> 90%**: downstream blockage (packer or labeler) — line auto-stops.
- Rising fast toward 96% with the capper stopped = capper jam upstream
  backing up; clear the jam (see TC-200 manual) and the table drains.

## OEE targets & shift model

| Component | Target |
|---|---|
| Availability | ≥ 90% |
| Performance | ≥ 95% (vs 600 bpm ideal) |
| Quality | ≥ 98.5% (reject fraction ≤ 1.5%) |
| **OEE** | **≥ 84%** |

Shifts: A 06:00–14:00, B 14:00–22:00, C 22:00–06:00. The KPI service
computes shift-cumulative OEE per equipment and rolls up to Line 1.

## Downtime reasons (andon buttons)

Changeover · Jam · Material · Break · Maintenance · Other.
Log within 2 min of a stop — unattributed downtime is reviewed daily.
Reject fraction is 1.5% nominal; > 6% during a fill-volume drift means the
checkweigher is rejecting underfills — see the FS-600 dosing valve SOP.

## Changeover SOP (target 25 min)

1. Run out bottles, stop infeed, CIP filler bowl (12 min)
2. Change cap chute + torque verify at 1.8 Nm (5 min)
3. Labeler reel + code date change (5 min)
4. Restart sequence: compressor pressure ≥ 6.8 bar → filler → capper →
   labeler → packer, then release infeed (3 min)
