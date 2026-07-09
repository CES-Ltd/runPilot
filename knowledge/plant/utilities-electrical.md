# Plant Electrical Distribution — Reference (Utilities)

Equipment: `utilities-elec` · Asset: Utilities / Electrical
Supply: 415 V 3-phase incomer, 50 Hz, 400 kVA transformer

## Incomer & power quality

| Parameter | Target | Alarm |
|---|---|---|
| Voltage | 415 V ±6% | outside band |
| Frequency | 50 Hz ±0.5 | outside band |
| Power factor | **≥ 0.90** | < 0.85 (utility penalty tariff) |
| Incomer current | ~262 A nominal | > 320 A sustained |

Power factor dips below 0.85 during compressor unloader faults or when the
capacitor bank stage 2 contactor sticks. The penalty tariff costs ≈ €480
per billing month — the `utilities-watch` workflow alarms on pf < 0.85.

## Panel load budgets (kW)

| Panel | Nominal | Budget cap | Feeds |
|---|---|---|---|
| Filling | 52 | 60 | FS-600 filler, rinser |
| Packaging | 28 | 35 | capper, labeler, packer |
| Utilities | 38 | 45 | GA-75 compressor, chillers |
| HVAC | 24 | 30 | hall climate |

Line stopped ≈ 32 kW total idle load (filling 14, packaging 8, HVAC
unchanged) — idle load above 40 kW overnight means something was left
running; check the energy dashboard's overnight window.

## Derived metrics

Incomer active power is computed by the `electrical-power` workflow:
P(kW) = √3 × V × I × pf / 1000 ≈ 173 kW nominal. Alarm at 210 kW.
Energy is integrated to kWh by the `energy-accumulator` workflow and
rolled hourly by the KPI service (`energy_kwh_1h`).

## Tariff windows (for energy optimization)

- Peak 08:00–20:00 weekdays: €0.21/kWh — schedule changeovers off-peak
- Off-peak 20:00–08:00 + weekends: €0.13/kWh
- Demand charge on 15-min max demand: keep < 260 kW; stagger machine
  restarts after downtime (compressor first, then filler, then packaging)
