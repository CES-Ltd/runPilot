"""One-shot demo seeder — run once (while runpilot is STOPPED) and the
product demos with a full day of life already in it:

  1. syncs the 5 simulated devices + 8 workflows from YAML into the store
     (and drops the stale single-device `sim-modbus` if present)
  2. seeds the ISA-95 asset tree (plant -> areas -> line -> equipment)
  3. backfills 24 h of readings into DuckDB at 1-min resolution (~56k rows)
     using the same PLANT model + scenarios as the live feed, on a timeline
     with real fault windows (overnight stop, changeover, capper jam,
     overheat, energy spikes, quality drift)
  4. writes yesterday's 3 shifts + today's current shift
  5. writes downtime_events matching the timeline
  6. computes production_runs from the timeline (OEE lands ~0.8-0.9)
  7. seeds 5 historical alarms (all cleared)

Idempotent: demo rows are `demo-` prefixed and delete-and-rewritten;
readings for the 5 sim devices are wiped and re-inserted.

Usage:
  uv run python scripts/seed_demo.py [--hours 24] [--data-dir data]
                                     [--config config/runpilot.local.yaml]
  uv run python scripts/seed_demo.py --check     # pure math, no DB writes
"""

from __future__ import annotations

import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from sim_feed import (  # noqa: E402
    PLANT,
    REJECT_FRACTION_DRIFT,
    REJECT_FRACTION_NORMAL,
    sample,
)

# ── Yesterday's timeline: minute-of-day -> (scenario, base offset) ────
# windows are (start_min, end_min, scenario)
TIMELINE_WINDOWS = [
    (195, 213, "downtime"),        # 03:15-03:33 infeed starvation
    (490, 520, "downtime"),        # 08:10-08:40 planned changeover
    (630, 652, "capper-jam"),      # 10:30-10:52
    (900, 940, "overheating"),     # 15:00-15:40
    (1020, 1080, "energy-spike"),  # 17:00-18:00
    (1200, 1320, "quality-drift"), # 20:00-22:00
]


def timeline(minute: int) -> tuple[str, int]:
    """Scenario + local elapsed seconds for a given minute of the day."""
    for start, end, name in TIMELINE_WINDOWS:
        if start <= minute < end:
            return name, (minute - start) * 60
    return "normal", 0


def synth_day(hours: int = 24) -> tuple[list[dict], list[tuple[int, float, float]]]:
    """Synthesize (readings, per-minute counters) for the trailing window.

    Returns readings as dicts ready for TimeSeriesDB.insert_readings and a
    [(minute, good, reject)] cumulative counter track.
    """
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = now - timedelta(hours=hours)
    from sim_feed import total_kw

    readings: list[dict] = []
    counters: list[tuple[int, float, float]] = []
    good = reject = energy = 0.0
    total_min = hours * 60
    for m in range(total_min):
        ts = start + timedelta(minutes=m)
        minute_of_day = ts.hour * 60 + ts.minute
        scenario, local_t = timeline(minute_of_day)
        values = sample(scenario, local_t)
        for key, (val, unit) in values.items():
            device, tag = key.split(".", 1)
            readings.append({
                "timestamp": ts, "tag_id": tag, "device_id": device,
                "value": round(val, 3), "raw_value": round(val, 3),
                "quality": "good", "unit": unit,
            })
        run = values["line-plc.line_run_state"][0]
        if run >= 0.5:
            rate = values["line-plc.line_speed"][0]  # units per minute
            rf = (REJECT_FRACTION_DRIFT if scenario == "quality-drift"
                  else REJECT_FRACTION_NORMAL)
            good += rate * (1 - rf)
            reject += rate * rf
        energy += total_kw(values) / 60.0  # kWh per minute step
        counters.append((m, good, reject))
        for device, tag, val, unit in (
            ("line-plc", "good_count", good, "units"),
            ("line-plc", "reject_count", reject, "units"),
            ("utilities-elec", "energy_total_kwh", energy, "kWh"),
        ):
            readings.append({
                "timestamp": ts, "tag_id": tag, "device_id": device,
                "value": round(val, 2), "raw_value": round(val, 2),
                "quality": "good", "unit": unit,
            })
    return readings, counters


# ── Asset tree ───────────────────────────────────────────────────────

ASSETS = [
    # (id, parent, type, level, name, criticality, metadata)
    ("plant-demo", None, "plant", 1, "Aurora Beverages — Plant 1", "high", {}),
    ("area-prod", "plant-demo", "area", 2, "Production", "high", {}),
    ("area-util", "plant-demo", "area", 2, "Utilities", "medium", {}),
    ("line-1", "area-prod", "line", 3, "Bottling Line 1 (600 bpm)", "high",
     {"design_speed_bpm": 600, "product": "Sparkling-500ml",
      "ideal_rate_per_min": 600}),
    ("line-plc", "line-1", "equipment", 4, "Line Conveyors & PLC", "high",
     {"device_id": "line-plc", "ideal_rate_per_min": 600}),
    ("filler", "line-1", "equipment", 4, "Rotary Filler F1", "critical",
     {"device_id": "filler"}),
    ("capper", "line-1", "equipment", 4, "Capper C1", "high",
     {"device_id": "capper"}),
    ("labeler", "line-1", "equipment", 4, "Labeler L1", "medium",
     {"device_id": "line-plc", "tags": ["labeler_speed"]}),
    ("packer", "line-1", "equipment", 4, "Case Packer P1", "medium",
     {"device_id": "line-plc", "tags": ["packer_speed"]}),
    ("utilities-elec", "area-util", "equipment", 4,
     "Main Incomer & MCC Panels", "high", {"device_id": "utilities-elec"}),
    ("compressor", "area-util", "equipment", 4, "Air Compressor AC1", "high",
     {"device_id": "compressor"}),
    ("demo-sen-filler-temp", "filler", "sensor", 5, "Filler Motor PT100",
     "medium", {"device_id": "filler", "tag": "filler_motor_temp"}),
    ("demo-sen-capper-vib", "capper", "sensor", 5, "Capper Vibration Probe",
     "medium", {"device_id": "capper", "tag": "capper_vibration"}),
    ("demo-sen-incomer-pf", "utilities-elec", "sensor", 5, "Incomer PF Meter",
     "medium", {"device_id": "utilities-elec", "tag": "power_factor"}),
    ("demo-sen-comp-press", "compressor", "sensor", 5, "Discharge Pressure",
     "medium", {"device_id": "compressor", "tag": "discharge_pressure"}),
]

# (asset, device, tag, tag_class[, params]) — powers the KPI/UNS/twin layer
BINDINGS = [
    ("line-plc", "line-plc", "line_run_state", "run_state"),
    ("line-plc", "line-plc", "good_count", "good_count"),
    ("line-plc", "line-plc", "reject_count", "reject_count"),
    ("line-plc", "line-plc", "line_speed", "speed"),
    ("line-plc", "line-plc", "accumulation_pct", "level"),
    ("filler", "filler", "filler_motor_temp", "temperature"),
    ("filler", "filler", "filler_vibration", "vibration"),
    ("filler", "filler", "x_axis_velocity", "speed"),
    ("filler", "filler", "y_axis_velocity", "speed"),
    ("filler", "filler", "fill_volume", "quality_measurement",
     {"usl": 503, "lsl": 497}),
    ("capper", "capper", "capper_vibration", "vibration"),
    ("capper", "capper", "capper_motor_temp", "temperature"),
    ("capper", "capper", "capper_speed", "speed"),
    ("utilities-elec", "utilities-elec", "panel_filling_kw", "power_kw"),
    ("utilities-elec", "utilities-elec", "panel_packaging_kw", "power_kw"),
    ("utilities-elec", "utilities-elec", "panel_utilities_kw", "power_kw"),
    ("utilities-elec", "utilities-elec", "hvac_kw", "power_kw"),
    ("utilities-elec", "utilities-elec", "energy_total_kwh", "energy_kwh"),
    ("compressor", "compressor", "discharge_pressure", "pressure"),
    ("compressor", "compressor", "comp_motor_temp", "temperature"),
    ("compressor", "compressor", "oil_temp", "temperature"),
]

SHIFT_TIMES = [("a", 6, 14), ("b", 14, 22), ("c", 22, 6)]

HIST_ALARMS = [
    # (suffix, tag, device, severity, message, minute_of_day, cleared_after_m)
    ("temp", "filler_motor_temp", "filler", "high",
     "Value 88.4 outside [15.0, 85.0]", 938, 12),
    ("jam", "good_count", "line-plc", "high",
     "Production stalled: no good units in 2 min", 633, 21),
    ("pf", "power_factor", "utilities-elec", "medium",
     "Value 0.78 outside [0.85, inf]", 1025, 8),
    ("vib", "capper_vibration", "capper", "medium",
     "Anomaly on capper_vibration: value 6.9 (zscore score 4.10)", 1268, 30),
    ("fill", "fill_volume", "filler", "high",
     "Value -4.2 outside [-3.0, 3.0]", 1290, 45),
]

# Technician work history for the plant log so the copilot can cite who did
# what. (asset_id, category, title, body, author, hours_ago, comments)
# comments = [(author, text, minutes_offset), ...]
PLANT_LOG = [
    ("capper", "fix", "Capper turret bearing replaced",
     "Vibration had climbed to Zone C (~7 mm/s). Replaced the four "
     "6205-2Z spindle bearings and re-greased. Vibration back to 1.9 mm/s.",
     "m.torres", 6,
     [("j.okafor", "Confirmed nominal on B shift, no recurrence.", 90)]),
    ("filler", "fix", "Fill volume drift — dosing valve seal kit",
     "Fill volume mean drifting toward 494 ml, Cpk under 1.3. Swapped the "
     "FS600-SK21 dosing valve seal kit on head 3. Re-centred to 500.1 ml.",
     "a.novak", 9,
     [("m.torres", "Nice, checkweigher reject rate dropped back to ~1.5%.",
       45)]),
    ("compressor", "issue", "GA-75 unloader hunting, PF penalty",
     "Compressor slamming load/unload; incomer power factor sagging below "
     "0.85 during spikes. Suspect unloader valve. Cleaned and reseated the "
     "minimum-pressure valve — hunting stopped.",
     "r.singh", 14,
     [("a.novak", "PF holding at 0.92 now. Watch it next peak window.", 60)]),
    ("line-1", "note", "Changeover to 500 ml SKU — 22 min",
     "Standard changeover. CIP filler bowl, cap chute + torque verify at "
     "1.8 Nm, labeler reel + date code. Restart sequence per SOP.",
     "j.okafor", 20, []),
    ("capper", "question", "Occasional cap cross-thread at 600 cpm",
     "Seeing 1-2 cross-threads per hour at full rate. Pick-off star "
     "alignment? Or cap chute feed. Logging for the next PM.",
     "a.novak", 30,
     [("m.torres", "Check chute rail gap — mine was 0.3 mm wide, tightened "
       "it and cross-threads stopped.", 120)]),
]


def seed(hours: int, data_dir: str, config_path: str) -> dict[str, int]:
    from runpilot.config.schema import load_config
    from runpilot.db.sqlite import AssetDB
    from runpilot.db.timeseries import TimeSeriesDB
    from runpilot.models.asset import Asset

    counts: dict[str, int] = {}
    cfg = load_config(config_path)
    data = Path(data_dir)
    data.mkdir(parents=True, exist_ok=True)

    asset_db = AssetDB(data / "assets.db")
    asset_db.connect()
    try:
        ts_db = TimeSeriesDB(data / "timeseries.duckdb")
        try:
            ts_db.connect()
        except Exception as exc:
            print(f"ERROR: cannot open DuckDB ({exc}).\n"
                  "Stop `runpilot start` first — DuckDB is single-writer.",
                  file=sys.stderr)
            sys.exit(2)

        # 1. store sync: devices + workflows from YAML, drop stale sim-modbus
        for d in cfg.devices:
            asset_db.save_device(d)
        for w in cfg.workflows:
            asset_db.save_workflow(w)
        asset_db.delete_device("sim-modbus")  # pre-plant single-device demo
        counts["devices"] = len(cfg.devices)
        counts["workflows"] = len(cfg.workflows)

        # 2. asset tree + tag-class bindings (feeds KPI/UNS/twin)
        for aid, parent, atype, level, name, crit, meta in ASSETS:
            asset_db.create_asset(Asset(
                id=aid, parent_id=parent, asset_type=atype, name=name,
                criticality=crit, metadata=meta,
            ))
        counts["assets"] = len(ASSETS)
        from runpilot.models.asset import TagBinding

        for spec in BINDINGS:
            asset_id, device, tag, cls = spec[:4]
            params = spec[4] if len(spec) > 4 else {}
            asset_db.save_binding(TagBinding(
                asset_id=asset_id, device_id=device, tag_name=tag,
                tag_class=cls, params=params,
            ))
        counts["bindings"] = len(BINDINGS)

        # 3. readings backfill (wipe sim devices first — idempotent)
        devices = list(PLANT)
        placeholders = ",".join("?" * len(devices))
        ts_db.conn.execute(
            f"DELETE FROM sensor_readings WHERE device_id IN ({placeholders})",  # noqa: S608
            devices,
        )
        readings, counters = synth_day(hours)
        for i in range(0, len(readings), 5000):
            ts_db.insert_readings(readings[i:i + 5000])
        counts["readings"] = len(readings)
        final_good, final_reject = counters[-1][1], counters[-1][2]

        now = datetime.now(timezone.utc)
        today = now.date()
        yesterday = today - timedelta(days=1)

        def day_ts(day, minute: int) -> str:
            return (datetime(day.year, day.month, day.day,
                             tzinfo=timezone.utc)
                    + timedelta(minutes=minute)).isoformat()

        conn = asset_db.conn
        for table in ("shifts", "downtime_events", "production_runs", "alarms",
                      "plant_log", "plant_log_comments"):
            conn.execute(
                f"DELETE FROM {table} WHERE id LIKE 'demo-%'"  # noqa: S608
            )

        # 4. shifts (yesterday's three + today's)
        for day in (yesterday, today):
            for name, start_h, end_h in SHIFT_TIMES:
                end_day = day if end_h > start_h else day + timedelta(days=1)
                conn.execute(
                    "INSERT INTO shifts (id, name, start_time, end_time) "
                    "VALUES (?, ?, ?, ?)",
                    (f"demo-shift-{name}-{day}", f"Shift {name.upper()}",
                     day_ts(day, start_h * 60), day_ts(end_day, end_h * 60)),
                )
        counts["shifts"] = 6

        # 5. downtime events matching the timeline
        downtimes = [
            ("demo-dt-1", "line-plc", 195, 213, "unplanned",
             "infeed", "Infeed starvation", f"demo-shift-c-{yesterday}"),
            ("demo-dt-2", "line-plc", 490, 520, "planned",
             "changeover", "Product changeover", f"demo-shift-a-{yesterday}"),
            ("demo-dt-3", "capper", 630, 652, "unplanned",
             "jam", "Cap chute jam", f"demo-shift-a-{yesterday}"),
        ]
        for did, equip, s, e, cat, sub, reason, shift in downtimes:
            conn.execute(
                "INSERT INTO downtime_events (id, equipment_id, start_time, "
                "end_time, category, subcategory, reason, shift_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (did, equip, day_ts(yesterday, s), day_ts(yesterday, e),
                 cat, sub, reason, shift),
            )
        counts["downtime_events"] = len(downtimes)

        # 6. production runs per shift, computed from the counter track
        def counters_at(minute_of_day: int) -> tuple[float, float]:
            # counters list is indexed by minutes since window start
            offset = (hours * 60) - (24 * 60)  # 0 for the default 24h
            idx = max(0, min(len(counters) - 1, minute_of_day + offset))
            _, g, r = counters[idx]
            return g, r

        runs = []
        for name, start_h, end_h in SHIFT_TIMES:
            s_min, e_min = start_h * 60, (end_h if end_h > start_h else 24) * 60
            g0, r0 = counters_at(s_min)
            g1, r1 = counters_at(e_min - 1)
            planned = sum((d[3] - d[2]) * 60 for d in downtimes
                          if d[4] == "planned" and s_min <= d[2] < e_min)
            unplanned = sum((d[3] - d[2]) * 60 for d in downtimes
                            if d[4] == "unplanned" and s_min <= d[2] < e_min)
            runs.append((
                f"demo-run-{name}-{yesterday}", "line-1",
                "Sparkling-500ml", day_ts(yesterday, s_min),
                day_ts(yesterday, e_min), int((e_min - s_min) * 600 * 0.92),
                int(g1 - g0), int(r1 - r0), planned, unplanned,
            ))
        # today's open run
        g_now, r_now = final_good, final_reject
        g_sod, r_sod = counters_at(6 * 60)
        runs.append((
            f"demo-run-live-{today}", "line-1", "Sparkling-500ml",
            day_ts(today, 6 * 60), None, 0,
            max(0, int(g_now - g_sod)), max(0, int(r_now - r_sod)), 0, 0,
        ))
        for row in runs:
            conn.execute(
                "INSERT INTO production_runs (id, line_id, product, "
                "start_time, end_time, target_count, good_count, "
                "reject_count, planned_downtime_s, unplanned_downtime_s) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row,
            )
        counts["production_runs"] = len(runs)

        # 7. historical alarms, all cleared
        for suffix, tag, device, sev, msg, minute, clear_m in HIST_ALARMS:
            created = day_ts(yesterday, minute)
            conn.execute(
                "INSERT INTO alarms (id, tag_id, device_id, severity, "
                "category, message, trigger_value, threshold, state, "
                "created_at, acknowledged_at, cleared_at) "
                "VALUES (?, ?, ?, ?, 'process', ?, NULL, NULL, 'cleared', "
                "?, ?, ?)",
                (f"demo-alm-{suffix}-{uuid.uuid4().hex[:6]}", tag, device,
                 sev, msg, created, day_ts(yesterday, minute + 2),
                 day_ts(yesterday, minute + clear_m)),
            )
        counts["alarms"] = len(HIST_ALARMS)

        # 8. plant log — technician work history (so the copilot can cite who
        #    did what last time). Backdated so they read as real history.
        for i, (asset, cat, title, body, author, when_h, comments) in enumerate(
            PLANT_LOG
        ):
            created = (yesterday + timedelta(hours=when_h)).isoformat()
            eid = f"demo-log-{i}"
            conn.execute(
                "INSERT INTO plant_log (id, title, body, asset_id, category, "
                "status, tags, author, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'resolved', '[]', ?, ?, ?)",
                (eid, title, body, asset, cat, author, created, created),
            )
            for j, (cby, ctext, coff) in enumerate(comments):
                conn.execute(
                    "INSERT INTO plant_log_comments (id, entry_id, author, "
                    "body, created_at) VALUES (?, ?, ?, ?, ?)",
                    (f"demo-log-{i}-c{j}", eid, cby, ctext,
                     (yesterday + timedelta(hours=when_h, minutes=coff + 20))
                     .isoformat()),
                )
        counts["plant_log"] = len(PLANT_LOG)
        conn.commit()
        ts_db.close()
    finally:
        asset_db.close()

    counts["final_good"] = int(final_good)
    counts["final_reject"] = int(final_reject)
    return counts


def _selfcheck() -> None:
    # timeline covers every minute with a valid scenario
    from sim_feed import SCENARIOS

    for m in range(1440):
        name, local_t = timeline(m)
        assert name in SCENARIOS and local_t >= 0
    # counters monotonic + downtime windows stall them
    readings, counters = synth_day(hours=24)
    goods = [g for _, g, _ in counters]
    assert all(b >= a for a, b in zip(goods, goods[1:])), "counters not monotonic"
    assert counters[-1][1] > 400_000  # ~600bpm x ~13h effective running
    # ~38 tags + 2 counters per minute
    assert len(readings) == 1440 * 39, len(readings)  # 36 PLANT + 3 derived
    # OEE math sanity on a synthetic shift
    from runpilot.models.production import ProductionRun
    run = ProductionRun(
        id="x", line_id="line-1", product="p",
        start_time=datetime(2026, 1, 1, 6, tzinfo=timezone.utc),
        end_time=datetime(2026, 1, 1, 14, tzinfo=timezone.utc),
        target_count=int(8 * 60 * 600 * 0.92),
        good_count=int(goods[14 * 60 - 1] - goods[6 * 60 - 1]),
        reject_count=3000, planned_downtime_s=1800, unplanned_downtime_s=1320,
    )
    oee = run.oee()["oee"]
    assert 0.5 < oee < 0.98, oee
    print(f"seed_demo self-check OK — {len(readings)} readings/day, "
          f"sample-shift OEE {oee:.2f}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--check" in args:
        _selfcheck()
        sys.exit(0)

    def _opt(flag: str, default: str) -> str:
        return args[args.index(flag) + 1] if flag in args else default

    hours = int(_opt("--hours", "24"))
    data_dir = _opt("--data-dir", "data")
    config = _opt("--config", "config/runpilot.local.yaml")
    result = seed(hours, data_dir, config)
    print("seeded:", ", ".join(f"{k}={v}" for k, v in result.items()))
    print(f"hint: continue live counters with\n  uv run python "
          f"scripts/sim_feed.py demo --counts {result['final_good']} "
          f"{result['final_reject']}")
