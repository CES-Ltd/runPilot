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
| Connect | 8 protocols out of the box: OPC-UA, Modbus TCP/RTU, Siemens S7, EtherNet/IP, MELSEC, FINS, MQTT — managed from the browser (forms, test-connection, tag **browse**, CSV import, AI tag-name mapper) |
| See | Live SSE API, DuckDB history, ISA-95 asset model, system health + Prometheus `/metrics` |
| Act | Visual workflow builder (transforms, thresholds, `expression` + sandboxed `python_code` nodes with Write-with-AI, PLC write-back with kill-switches) |
| Think | On-edge AI: anomaly nodes, LLM analysis nodes, operator chat with tools + skills, workflow generation from a prompt — **any LLM vendor** (Anthropic/MiniMax/OpenAI/Azure Foundry/Ollama/vLLM) via a fallback chain |
| Share | MQTT, HTTP, Kafka, Azure Event Hubs, AWS Kinesis outputs with store-and-forward buffering |
| Run | Browser-managed users/devices/connectors (hot-applied, no restart), DB backup, config export/import |
| Trust | RBAC, audit log on every mutation, human-confirm gates on PLC writes, offline degradation |

**Positioning vs. the market** (Litmus Edge, HighByte, N3uron, Ignition):
we match the table stakes — driver breadth, tag browse/CSV, store-and-forward,
UNS/asset modeling, fleet-ready — while leading where incumbents are weakest:
a **conversational AI surface** (onboarding, authoring, triage) they don't
ship, and transparent self-service instead of opaque per-device licensing.
Scope stays a pure **data aggregator** — no HMI screen designer, no MES
modules; land data into the cloud analytics the customer already owns.

## Roadmap

### Horizon 1 — remove the last friction from day one  ✅ SHIPPED

1. ✅ **Browser device management + tag browse + CSV + AI mapper** — tags
   are discovered/imported, not hand-typed in YAML.
2. ✅ **Dashboards-lite** — built-in 12-col tile grid (live value, gauge,
   sparkline, alarm list, KPI card), YAML-seeded, no Grafana needed.
3. ✅ **Alarm management suite** — auto-clear on return-to-normal (with
   hysteresis), shelving, escalation policies with connector
   notifications, per-tag flood caps.
4. ✅ **Sparkplug B** — publish (NBIRTH/NDATA with aliasing, hand-rolled
   minimal protobuf, zero new deps). Ingest: use the MQTT driver.
5. ✅ **Database & cloud sinks** — TimescaleDB/PostgreSQL, InfluxDB,
   S3/MinIO archival, AWS IoT Core (MQTT+x509), Azure IoT Hub (SAS),
   GCP Pub/Sub — all behind the registry with store-and-forward.
   *Beta: mock-verified, not yet run against live cloud accounts.*
6. ✅ **KPI framework + six insight apps** — `tag_class` bindings feed
   OEE (A×P×Q with parent rollup), energy baselines + overspend alarms,
   predictive-maintenance health scores (IsolationForest w/ stats
   fallback), SPC (X-bar/R, EWMA, Cp/Cpk), anomaly v2, and a digital-twin
   asset mirror. Primitives + LLM narration, not MES modules.

### Horizon 2 — from pilot to plant (months)

7. **Fleet management** — a cloud plane to enroll edge boxes, push signed
   config/workflow bundles, roll back. ✅ *Store-and-forward transport
   shipped* (sync-agent: MQTT/HTTPS, bandwidth-governed, alarm-priority);
   the central console remains (needs a second product surface).
8. ✅ **Predictive maintenance starter** — IsolationForest on-edge with
   statistical fallback, 0–100 health scores, health alarms + LLM
   explanation. Remaining: model registry, "days to threshold" RUL.
9. ✅ **Unified Namespace mode** — UNS publisher maps bound tags to
   enterprise/site/area/line/equipment/tag over any MQTT connector;
   AI auto-contextualization proposes the hierarchy from a tag dump.
10. ✅ **Operator andon + shift log** — one-tap downtime reasons (Twin
    page + kiosk), AI-drafted shift-handover + daily reports from
    alarms/production/KPIs.
11. **Report pack** — ✅ markdown/JSON handover + daily endpoints shipped;
    PDF + scheduler deferred (dependency tax; external cron covers it).
12. ✅ **Digital twin lite** — per-asset page: live bound values, KPIs,
    health badge, alarms, bindings editor, sparklines.

### Horizon 3 — the human-centric differentiators (quarters)

13. **Operator copilot at the line** — ✅ *kiosk mode shipped* (fullscreen
    per-asset live tiles + andon + AI chat over the agent tools, `?kiosk=1`).
    Remaining: voice input, multilingual, dedicated hardware packaging.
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
