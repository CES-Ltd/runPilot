# RunPilot — the Industry 5.0 first-step accelerator

**Positioning.** Most factories don't fail at "smart factory" because the
technology is hard — they fail at the *first step*: data is locked in ten
different PLC brands, integrators quote six months for a pilot, and the
plant team can't iterate without vendors. RunPilot's job is to collapse that
first step to one afternoon on one edge box:

> Plug an edge device into the OT network → tags flowing in 15 minutes →
> a visual workflow + alarm in 30 → data streaming to your cloud in 60 →
> an AI assistant the operators can actually ask questions.

Industry 5.0 adds the human-centric lens: the goal is not lights-out
automation but **operators and engineers amplified by AI**, with resilience
and sustainability as first-class outcomes. RunPilot's architecture already
matches: human-confirmed AI actions, on-edge intelligence that works
offline, and audit trails everywhere.

## What the accelerator already delivers (today)

| Pillar | Capability |
|---|---|
| Connect | 8 protocols out of the box: OPC-UA, Modbus TCP/RTU, Siemens S7, EtherNet/IP, MELSEC, FINS, MQTT |
| See | Live SSE dashboards-ready API, DuckDB history, ISA-95 asset model |
| Act | Visual workflow builder (transforms, thresholds, code/expression nodes, PLC write-back with kill-switches) |
| Think | On-edge AI: anomaly nodes, LLM analysis nodes, operator chat with tools + skills, workflow generation from a prompt |
| Share | MQTT, HTTP, Kafka, Azure Event Hubs, AWS Kinesis outputs with store-and-forward buffering |
| Trust | RBAC, audit log on every mutation, human-confirm gates on PLC writes, offline degradation |

## Roadmap

### Horizon 1 — remove the last friction from day one (weeks)

1. **Commissioning wizard** — guided UI flow: pick protocol → scan/enter
   address → live value preview → byte-order auto-fix suggestions → save
   device. Turns the YAML config into a click path (schema + hot-reload
   already exist).
2. **Tag browse** — OPC-UA browse and pycomm3 `get_tag_list()` so tags are
   *discovered*, not typed. Biggest single time-saver on real sites.
3. **OEE / line dashboard** — availability × performance × quality tiles on
   top of the existing production model and OEE math; downtime Pareto chart.
4. **Alarm management suite** — auto-clear on return-to-normal, shelving,
   escalation policies, flood suppression (the AI triage skill exists;
   make the state machine do the work).
5. **Sparkplug B** — both ingest and publish; instant compatibility with
   the Ignition/HiveMQ UNS ecosystem.
6. **Database sinks** — TimescaleDB/PostgreSQL and S3/Parquet connectors
   (the registry makes each a ~150-line addition).

### Horizon 2 — from pilot to plant (months)

7. **Fleet management** — a lightweight cloud plane to enroll edge boxes,
   push signed config/workflow bundles, and roll back; finish the
   store-and-forward cloud sync (transport stub exists).
8. **Predictive maintenance starter** — Isolation Forest on-edge (config
   flag already reserved), model registry, "days to threshold" trend
   projections surfaced as maintenance advisories.
9. **Unified Namespace mode** — publish everything into a structured UNS
   topic tree derived from the ISA-95 asset model, so RunPilot slots into
   existing enterprise architectures instead of competing with them.
10. **Operator andon + shift log** — one-tap downtime reasons at the line,
    AI-drafted shift handover reports from alarms/production data.
11. **Report pack** — scheduled OEE/energy/alarm PDF or email digests
    (management buy-in is what funds step two).
12. **Digital twin lite** — asset-centric view: per-equipment page with
    live tags, history, alarms, maintenance notes, and AI summary.

### Horizon 3 — the human-centric differentiators (quarters)

13. **Operator copilot at the line** — voice/kiosk chat grounded in the
    plant's own manuals (RAG) and live data; multilingual for real
    workforces.
14. **Energy & sustainability module** — kWh/unit tracking, idle-load
    detection, CO₂ reporting; often the fastest ROI story in the first
    smart-factory business case.
15. **Closed-loop optimization with guardrails** — AI-proposed setpoint
    changes that always route through the confirm gate + WriteGuard,
    building trust before autonomy.
16. **Resilience pack** — edge HA pairs, offline-first everything,
    cyber-hardening (IEC 62443 alignment), signed workflow provenance.

## Why this wins the "first step" deal

- **Time-to-first-value in hours**, on a €200 edge box — not a platform
  program with a steering committee.
- **No rip-and-replace**: reads the PLCs the plant already owns, feeds the
  cloud the enterprise already chose (Kafka/Event Hubs/Kinesis).
- **The plant team stays in control**: visual workflows + AI generation
  mean the process engineer iterates without integrators.
- **Trust by construction**: every AI action is explainable, confirmable,
  and audited — the Industry 5.0 requirement most platforms bolt on last.
