---
created_at: 2026-07-08T13:36:05.315441+00:00
created_by_agent: lumi-desktop
confidence: high
description: "User-approved plan: runpilot-edge-scada-plan"
kind: approved-plan
plan_stem: runpilot-edge-scada-plan
epic_id: e823deb1-e625-4066-a531-4e80e9b1c52c
story_count: 5
task_count: 142
approved_at: 2026-07-08T13:36:05.315441+00:00
---

# RunPilot Edge SCADA Platform

## Goal

Build and deploy a production-ready edge-compute SCADA platform that connects to industrial PLCs via standard protocols, processes sensor data through configurable YAML workflows, provides on-device AI insights (local or cloud LLM, config-based), supports technician knowledge profiles backed by embedded vector stores, and syncs learnings to cloud — all optimized for bandwidth-constrained factory edge devices with 4GB+ RAM. A technician with a YAML file and a browser should be able to commission a new device, connect PLCs, and start collecting data without writing code.

## Critical files

- `pyproject.toml` — project dependencies, build config
- `src/runpilot/config/schema.py` — Pydantic v2 config validation (central config spine)
- `src/runpilot/drivers/base.py` — PLC driver interface (Protocol ABC)
- `src/runpilot/pipeline/stages.py` — validate/enrich/aggregate processing stages
- `src/runpilot/connectors/base.py` — output connector interface
- `src/runpilot/ai/llm/provider.py` — LiteLLM wrapper with fallback chain
- `src/runpilot/ai/rag/retriever.py` — hybrid search with asset filtering
- `src/runpilot/ai/anomaly/detector.py` — statistical + ML anomaly detection
- `src/runpilot/security/auth.py` — authentication and RBAC
- `src/runpilot/sync/daemon.py` — cloud sync orchestrator
- `proto/runpilot/telemetry/v1/telemetry.proto` — wire format schema
- `config/` — YAML config files (drivers, workflows, connectors, AI, security)
- `docker-compose.edge.yml` — production deployment
- `install.sh` — single-command edge deployment

## Step-by-step

### Story 1: Project Foundation & Config Infrastructure

- Initialize Python 3.11+ project with `pyproject.toml`, `uv` for deps, `ruff` for linting
- Define global config schema using Pydantic v2: devices, connectors, workflows, AI, security — all validated at startup with clear error messages including YAML paths
- Create Docker Compose skeleton with network isolation: `plc-net` (OT, no internet), `internal` (inter-service), `frontend` (web UI port), `cloud` (sync-agent egress only)
- Also support native systemd deployment (no Docker) for 2-4GB devices where Docker overhead is prohibitive — install script auto-selects based on hardware profile
- Set up structured logging with `structlog` (JSON for machine parsing, console for dev)
- Create CLI entry point (`runpilot` command) with subcommands: `start`, `validate-config`, `status`, `version`
- Set up Protobuf schema and codegen for telemetry wire format
- Acceptance: `runpilot validate-config` validates YAML and reports errors; `runpilot start` launches all services; Docker compose builds and runs on x86; Protobuf codegen produces Python bindings

### Story 2: PLC Driver Layer

- Implement driver interface as `typing.Protocol`: `connect`, `disconnect`, `read_tags`, `write_tag` (disabled by default), `subscribe`, `health_check`, `get_capabilities`
- OPC-UA adapter (`asyncua`): subscription mode (native push) + polling fallback, certificate management (auto-generate self-signed on first run), security policy config
- Modbus TCP adapter (`pymodbus` 3.x async): register grouping optimization (merge contiguous registers into single read), byte-order config per device (`big`, `little`, `big_word_swap`, `little_word_swap`)
- Driver Manager: connection lifecycle state machine (INIT → CONNECTING → CONNECTED → DISCONNECTED → BACKOFF), exponential backoff with jitter (1s initial, 60s max, ±25% jitter), concurrent reconnection limit to prevent thundering herd
- Tag management: YAML config per device with poll groups, deadband filtering (absolute or percentage), scaling (`value = raw * factor + offset`), quality flags
- Data normalizer: all readings → `TagReading(timestamp_utc, tag_id, value, raw_value, quality, unit, data_type, device_id, sequence)` — quality is GOOD/UNCERTAIN/BAD, never raises for partial failures
- Config hot-reload via SIGHUP or API (validate-before-swap, never partial apply)
- MVP scope: OPC-UA + Modbus TCP only. S7 (`python-snap7`) and EtherNet/IP (`pycomm3`) are P1 (Month 2-3). Sparkplug B is P2. PROFINET deferred indefinitely (no viable Python lib).
- Acceptance: 2 PLCs (1 OPC-UA, 1 Modbus TCP) configured via YAML producing normalized TagReadings; auto-reconnection within 60s of cable pull; <128MB RAM with 50 tags at 1s polling; 72h soak test on RPi 4 without memory growth

### Story 3: Data Model & Asset Registry

- ISA-95 aligned asset hierarchy: Plant → Area → Line → Station → Equipment → Sensor
- SQLite schema: `assets` table with `id`, `parent_id`, `asset_type` (enum), `isa95_level`, `name`, `metadata` (JSON), `criticality`, `status`, `config_hash`
- Sensor taxonomy covering 9 categories (temperature, pressure, vibration, flow, level, proximity, power, environmental, vision) with metadata schema per type: unit, range, precision, calibration dates, thresholds (warning/alarm high/low + rate-of-change)
- Production data model: `production_runs` (OEE components), `downtime_events` (ISA-95 / Semi E10 classification: planned/unplanned × sub-categories), `shifts`
- Alarm/event schema: `alarms` table with state machine (active/unacknowledged → acknowledged → cleared), severity (critical/high/medium/low/info), category (process/equipment/safety/quality)
- DuckDB for time-series analytics: `sensor_readings` partitioned by day, `downsampled_1min`, `downsampled_1hr`, `aggregates_1d` — single-process access via internal RPC to avoid file locking issues
- Acceptance: 1000-asset hierarchy loads in <2s on RPi 4; OEE calculable from production_runs for any time window; alarm state machine rejects invalid transitions; recursive CTE returns full asset path

### Story 4: Streaming Pipeline & Output Connectors

- NATS embedded bus with JetStream persistence for at-least-once delivery
- Subject namespace: `{stage}.{source_id}.{tag_group}.{tag_name}` where stage = raw|validated|enriched|aggregated
- Processing stages as independent asyncio task groups (separate failure domains, own NATS connections, heartbeat on `_sys.health.{stage}`):
  - **Validator**: type coercion, range check (soft/hard limits), staleness detection, quality bitfield assignment. Never drops — flags and forwards.
  - **Enricher**: inject asset context (area, line, equipment_type), unit conversion (canonical units), computed tags (expressions)
  - **Aggregator**: tumbling windows (configurable: 10s/1m/5m/1h), statistics (min, max, mean, std, count, first, last), deadband suppression
- Protobuf wire format: `TelemetryPoint`, `AggregatedPoint`, `TelemetryBatch`, `Alert` with `AssetContext` and `EngineeringUnit` messages. JSON fallback via `MessageToJson`.
- Output connector interface (`OutputConnector` ABC): `start`, `send_batch`, `stop`, `health`, `config_schema`. State machine: INIT → RUNNING → DEGRADED → SUSPENDED → DRAINING.
- MVP connectors: **MQTT forwarder** (QoS 1, topic template, lightweight) + **HTTP webhook** (POST, batch, configurable headers). Kafka producer and S3 uploader as P1.
- 3-tier buffering per connector: in-memory ring buffer → SQLite WAL (crash-safe) → drop policy (oldest/newest/block)
- Backpressure: slow consumer detection, exponential backoff (1s→300s), retry budget before SUSPENDED, auto-resume after cooldown
- Acceptance: 10,000 pts/s sustained on 4-core ARM; end-to-end latency <100ms p99; zero message loss on 30-min network outage via WAL replay; Protobuf single-point <200 bytes

### Story 5: Workflow Engine

- YAML workflow schema: `apiVersion`, `sources` (NATS subscribe), `transforms` (DAG nodes), `destinations` (connector refs or NATS publish)
- DAG builder: parse YAML → validate JSON Schema → build directed acyclic graph → detect cycles → generate subscription plan → instantiate executors
- Built-in transform types (MVP): `unit_convert`, `deadband_filter`, `rolling_average`, `aggregate`, `threshold_alert` (with sustained-duration logic), `expression` (math on tags), `rate_of_change`, `filter`
- P1 transforms: `interpolate`, `rename`, `enrich`, `python_udf` (sandboxed)
- Runtime management: add/remove/modify workflows via config reload, per-workflow resource limits (memory, CPU, buffer depth)
- Error handling: configurable per workflow — `skip_and_log` | `stop_workflow` | `use_last_good`
- Acceptance: 5-transform workflow processes 1000 msg/s with <50ms added latency; circular dependencies detected at compile time; workflows hot-reloadable; resource limits enforced

### Story 6: On-Device AI & Knowledge System

- **LLM integration**: LiteLLM wrapper with fallback chain:
  - On 8GB+ devices: Ollama local (Phi-3-mini Q4 or Gemma 2B Q5) → cloud API → cached insight → rule-based template
  - On 4GB devices: Cloud API → cached insight → rule-based template (NO local LLM — insufficient RAM after other components)
  - On 2GB devices: Rule-based templates only
  - Config YAML selects provider, model, timeouts, temperature, token limits
- **Prompt templates** (Jinja2): anomaly_explanation, maintenance_advice, trend_analysis, equipment_lookup — grounded in retrieved docs, never fabricate data, include safety disclaimer
- **RAG pipeline**: Document ingestion (PDF via PyMuPDF, DOCX via python-docx, TXT, CSV) → semantic chunking (section-aware, 384 tokens target, 50 token overlap) → embedding (all-MiniLM-L6-v2, 80MB ONNX, 384-dim, on-device) → LanceDB upsert
- **Vector store**: LanceDB embedded (primary, always-on). ONE cloud connector stub (abstract `VectorStoreConnector` interface with `search`, `upsert`, `delete`, `health_check`) — implement Qdrant as first cloud option since it's open-source and self-hostable. Others (Pinecone, Weaviate, ChromaDB, Milvus) added on customer demand, not in MVP.
- **Retrieval**: Semantic search with asset-context metadata filtering (query about Pump-001 never returns Conveyor-003 docs). Pure semantic for MVP; add hybrid (keyword blend) when retrieval quality data warrants it.
- **Technician knowledge profiles**: YAML files keyed to equipment types (not org chart). Each profile contains: equipment scope (types, manufacturers, models), sensor interpretation rules (normal behavior, anomaly signatures), troubleshooting decision trees, maintenance schedules, spare parts, safety notes. Profiles become RAG retrieval context.
- **Anomaly detection**: Statistical detectors (always-on, ~0 CPU): Z-score, IQR, rate-of-change. ML detector (periodic): Isolation Forest (scikit-learn, ~5MB, <50ms per batch). Autoencoder deferred to 8GB+GPU devices only.
- **Alert manager**: Dedup window (configurable, default 300s), severity classification (info/warning/critical), escalation (N repeats → escalate), rate limiting. Context-aware suppression: suppress during known process transitions (batch startup, grade change) using production_runs state.
- **LLM explanation**: Auto-generate for critical anomalies, on-demand for warnings. Build context: sensor data + anomaly details + RAG-retrieved docs. Cache explanations.
- **Resource management**: Lazy model loading (load on first query), idle unload (5min default), inference priority queue (P0: operator query <5s SLA, P1: critical anomaly <30s, P2: background <60s), memory budget enforcement, GPU detection (CUDA on Jetson, OpenVINO on Intel iGPU, CPU fallback)
- Acceptance: RAG retrieval <200ms p95 on RPi 5; embedding model runs on-device with no network; local LLM <5s for 256 tokens on 8GB device; fallback chain completes within 30s worst case; 72h soak test stable; works fully offline (rule-based + cached insights when no LLM)

### Story 7: Security & Compliance

- **Authentication**: Local user accounts (bcrypt hashed passwords, SQLite store) for MVP. LDAP/OIDC integration as P1. Session tokens with configurable TTL. Offline-capable (cached credentials with limited TTL when cloud auth unavailable).
- **RBAC**: Four roles — `viewer` (read dashboards), `operator` (acknowledge alarms, view data), `engineer` (modify config, manage workflows, manage knowledge), `admin` (user management, PLC write access, security settings). Role-permission matrix enforced at API layer.
- **TLS**: OPC-UA connections use mutual TLS (auto-generated self-signed certs, CLI tool for cert export/trust). Web UI served over HTTPS (self-signed or user-provided cert). Cloud sync over TLS 1.3. Modbus TCP has no TLS — document limitation, recommend network segmentation.
- **Secrets management**: All credentials via environment variables or Docker secrets. Never plaintext in YAML. Config validation rejects plaintext password fields.
- **Audit logging**: Immutable append-only log (SQLite WAL) for all: config changes, tag writes, alarm acknowledgments, user logins, workflow modifications, knowledge ingestion. Each entry: timestamp, user_id, action, target, before/after. Retention: 2 years minimum, sync to cloud.
- **PLC write safety**: Write-tag disabled by default. Requires `admin` role + explicit `writable: true` per tag in config + confirmation prompt in UI. Rate-limited (max N writes per minute per tag). All writes audit-logged.
- **Network hardening**: Docker network isolation enforces OT/IT separation. Only sync-agent has cloud egress. PLC drivers cannot reach internet. Firewall rules documented.
- Acceptance: Unauthenticated API requests return 401; viewer cannot modify config; PLC write requires admin + explicit config; audit log captures all mutations; secrets never appear in logs or config dumps

### Story 8: Web UI & REST API

- **Backend**: FastAPI with SSE (Server-Sent Events) for live sensor updates — lighter than WebSocket, simpler, sufficient for dashboard refresh
- **REST API**: endpoints for — live sensor values, historical queries (DuckDB), alarm list/acknowledge, asset tree, workflow status, connector health, system health, config CRUD, knowledge search (RAG query)
- **Dashboard**: Lightweight frontend (Preact or vanilla JS + Alpine.js — no heavy framework for edge) served as static assets by FastAPI
  - Real-time sensor overview (live values, sparklines, quality indicators)
  - Alarm panel (active/acknowledged/cleared, severity filter, acknowledge action)
  - Asset tree navigator (drill from plant → equipment → sensor)
  - Workflow status (running/stopped/errored per workflow)
  - System health (per-container status, disk/RAM/CPU, bandwidth usage, sync status)
  - AI chat interface (ask questions about equipment, get RAG-backed answers)
- **Commissioning wizard**: Step-by-step setup flow for new deployments — network scan for PLCs, connection test, tag discovery (OPC-UA browse), basic config generation, validation, first-data confirmation
- **Responsive**: Works on tablets (common on factory floor), minimum 768px width
- **Offline**: Service worker caches static assets; dashboard works without cloud
- Acceptance: First paint <2s on local network; SSE updates at 1Hz; commissioning wizard produces valid config for discovered PLC; works on Chrome/Firefox/Safari; 10 concurrent SSE clients on RPi 4

### Story 9: Edge Optimization & Deployment

- **Bandwidth optimization pipeline** (applied in order): deadband filtering (60-90% reduction) → delta encoding (50-70%) → batch window (configurable: alarms 0s, events 5s, trending 30-60s) → zstd compression level 3 (3-5:1 ratio). Net: ~30:1 reduction (50 MB/hr raw → 1.7 MB/hr compressed for 1000 sensors at 1Hz).
- **Bandwidth governor**: Token bucket per priority lane — P0 alarms (20% budget, never throttled, borrows from next hour if needed), P1 events (30%), P2 trending (50%, first to throttle). Configurable bytes/hour budget.
- **Storage retention**: Raw readings 7d → 1-min aggregates 30d → 1-hr aggregates 90d → daily aggregates indefinite. Purge during low-activity window (configurable, default 02:00 local). Disk pressure threshold at 85% forces early purge.
- **Storage safety**: Document USB SSD requirement for production (SD cards will fail under sustained write). Install script warns if running on SD card. tmpfs for ring buffers to reduce writes.
- **Hardware profiles**: `rpi4-4gb` (conservative, no local LLM, Docker optional), `rpi5-8gb` (full features), `jetson-orin` (GPU-enabled inference), `intel-nuc` (x86 optimized). Auto-detected at install time.
- **Deployment**: Docker Compose (8GB+ devices) or native systemd units (4GB devices). Per-container/service memory and CPU limits. Single-command install script with hardware auto-detection, dependency install, config generation, systemd service creation.
- **Watchdog**: Monitors container/service health, disk usage, CPU temp, RAM pressure. Auto-restarts failed services within 10s. Alerts on disk >85%, CPU temp >80C, OOM events. Publishes system metrics to internal NATS.
- **Graceful degradation policy**: Memory pressure → unload LLM first → reduce DuckDB cache → shed P2 trending data → shed P1 events → never shed P0 alarms. Disk pressure → stop raw retention first → force downsample → alert. CPU saturation → PLC polling + alarm engine have highest priority, analytics/AI are best-effort.
- Acceptance: 1000 sensors on RPi 4 uses <2.5GB steady state; bandwidth <2 MB/hr typical; cold boot to data collection <90s; watchdog detects and restarts crashed service within 15s; graceful degradation maintains PLC data collection under memory pressure

### Story 10: Cloud Sync & Operations

- **Delta sync**: Per-stream last-synced timestamp (SQLite). Query new data → delta encode → compress → transmit. Priority: alarms first, aggregated data second, raw data never (too large).
- **Transport**: MQTT 5 + TLS 1.3 primary (low overhead, persistent connection, QoS 1). HTTPS chunked POST fallback.
- **Store-and-forward**: Disk-backed queue (SQLite). Drain oldest-first on reconnect. Queue size capped (configurable, default 1GB). Overflow → drop oldest P2, keep P0/P1.
- **Conflict resolution**: Edge authoritative for sensor data (append-only merge). Cloud authoritative for config and model updates. Local override flag for emergency config changes (synced back as "pending review").
- **OTA model updates** (AI models only, not LLM weights): Download to staging → checksum verify → shadow-run 1 hour → if performance ≥ current: atomic swap → monitor rollback triggers 24h → report status. Auto-rollback on error rate spike >2x.
- **Knowledge sync**: Cloud pushes new knowledge chunks (delta only, checksummed). Edge pulls during off-peak bandwidth window. Edge uploads anonymized anomaly summaries + aggregated query patterns (never raw sensor data or raw queries).
- **Platform updates**: Docker image pull (layer-cached, bandwidth-conscious) or dpkg/rpm package for native. Database migration scripts versioned alongside code. Rollback: keep N-1 version on disk, systemd `rollback` subcommand.
- **Backup**: Nightly SQLite backup to secondary partition + config YAML snapshot. Cloud backup of config + knowledge embeddings (not raw sensor data). Restore script for fresh device provisioning from cloud backup.
- Acceptance: Resumes after 30-day offline with no data loss (within queue capacity); sync stays within bandwidth budget ±5%; model rollback completes automatically on regression; backup/restore verified round-trip; no raw sensor data leaves the factory

## Risks

- **Security gaps in OT protocols** — Modbus TCP has no authentication or encryption. Mitigate: network segmentation (Docker networks / VLANs), document limitation, recommend OPC-UA migration path for security-sensitive tags.
- **ARM cross-compilation for snap7** — No official ARM wheels for python-snap7. Mitigate: pre-build libsnap7.so for ARM64 in CI, include in Docker image / install package. Defer S7 to P1.
- **SD card wear-out** — 4 persistence engines (SQLite, DuckDB, NATS JetStream, LanceDB) writing continuously. Mitigate: USB SSD strongly recommended for production; tmpfs for ring buffers; write coalescing; SD card health monitoring via watchdog.
- **Python GIL at scale** — CPU-bound work (protobuf serialization, zstd, aggregation) serializes on GIL. Mitigate: processing stages as separate processes (multiprocessing) not just asyncio tasks; profile and move hot paths to Cython if needed.
- **DuckDB concurrent access** — Single-process database, file-level locking. Mitigate: single DuckDB gateway process with async query interface; other services query via internal API, not direct file access.
- **LLM hallucination producing unsafe advice** — Mitigate: all AI output labeled "advisory, not prescriptive"; grounded in retrieved docs; never generate safety-critical instructions without doc backing; facility can disable LLM features entirely; audit log of all AI-generated advice.
- **NATS JetStream single point of failure** — Mitigate: JetStream data directory on separate volume with periodic backup; graceful degradation to direct PLC-to-SQLite buffering if NATS is down; fast restart (<5s).
- **Anomaly detection false positive fatigue** — Z-score/IQR produce noise during process transitions. Mitigate: context-aware suppression using production_runs state (batch startup, grade change); configurable learning periods; operator feedback to tune thresholds.
- **PLC connection limits** — Some PLCs support very few concurrent TCP connections (S7-1200: max 8). Mitigate: one connection per device (default), document connection budget, connection sharing with per-device lock.
- **Clock drift when offline** — RTC drift during extended offline periods. Mitigate: NTP when available; PLC timestamp as source-of-truth option; monotonic clock for intervals; reconcile on cloud sync.
- **Commissioning complexity** — Real factory deployment requires physical PLC access, network configuration, tag verification. Mitigate: commissioning wizard in Web UI, OPC-UA tag browser, connection test tools, pre-built config templates.

## Notes (not routed to sprint board)

### Team Composition for Execution
- **scada-plc-engineer**: Stories 2, 3 (PLC drivers, data model)
- **streaming-data-architect**: Story 4 (pipeline, connectors)
- **edge-compute-engineer**: Stories 9, 10 (optimization, sync, deployment)
- **ai-engineer**: Story 6 (AI, RAG, anomaly detection)
- **backend-architect**: Stories 1, 5 (foundation, workflow engine)
- **security-auditor**: Story 7 (security, compliance)
- **frontend-developer**: Story 8 (web UI, API, commissioning wizard)

### MVP vs P1 Scope
**MVP (Stories 1-10)**: OPC-UA + Modbus TCP drivers, NATS pipeline, MQTT + HTTP connectors, workflow engine, AI with LLM fallback chain, LanceDB vector store, basic web UI, security, edge deployment, cloud sync.

**P1 (post-MVP)**: S7 + EtherNet/IP drivers, Kafka + S3 connectors, hybrid search, Qdrant cloud connector, LDAP/OIDC auth, autoencoder anomaly detection, visual workflow editor, multi-node fleet management.

**P2 (future)**: PROFINET (needs C FFI), federated learning, five additional vector DB connectors, full digital twin modeling, MES integration.

### Challenger Findings Integrated
- Added Story 7 (Security) — was completely absent
- Added Story 8 (Web UI) — was in architecture but had no implementation scope
- Added commissioning wizard to Story 8
- Fixed memory budget: 4GB devices get NO local LLM (cloud/rule-based only), 8GB+ get Ollama
- Cut federated learning from MVP (moved to P2)
- Cut 5 extra vector DB connectors (keep LanceDB + 1 cloud stub)
- Cut AMQP/S3/gRPC connectors from MVP (moved to P1)
- Added graceful degradation policy to Story 9
- Added audit logging to Story 7
- Added DuckDB single-process gateway pattern to Story 3
- Added backup/restore to Story 10
- Added context-aware anomaly suppression to Story 6
- Added PLC write safety controls to Story 7
