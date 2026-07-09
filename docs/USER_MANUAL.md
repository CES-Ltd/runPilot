# RunPilot User Manual

**Version 0.1.0** — Edge-Compute SCADA Platform for Smart Factories

---

## Table of Contents

1. [Overview](#1-overview)
2. [Installation & Startup](#2-installation--startup)
3. [Configuration Reference](#3-configuration-reference)
4. [Authentication & Security](#4-authentication--security)
5. [The Web Interface](#5-the-web-interface)
6. [Devices & PLC Drivers](#6-devices--plc-drivers)
7. [Data Pipeline](#7-data-pipeline)
8. [Workflows & Transforms](#8-workflows--transforms)
9. [Code Studio (Custom Code)](#9-code-studio-custom-code)
10. [Alarms](#10-alarms)
11. [Dashboards](#11-dashboards)
12. [KPIs & Production](#12-kpis--production)
13. [Output Connectors](#13-output-connectors)
14. [Unified Namespace (UNS)](#14-unified-namespace-uns)
15. [AI Features](#15-ai-features)
16. [Cloud Sync](#16-cloud-sync)
17. [Monitoring & Observability](#17-monitoring--observability)
18. [Backup & Restore](#18-backup--restore)
19. [REST API Reference](#19-rest-api-reference)
20. [Environment Variables](#20-environment-variables)
21. [Troubleshooting](#21-troubleshooting)

---

## 1. Overview

RunPilot is a single-process, edge-compute SCADA platform that connects to industrial PLCs, processes telemetry through a real-time pipeline, and serves a browser-based operator interface. It is designed to run on modest hardware at the factory edge (a small industrial PC, a Raspberry Pi 4+, or a VM).

**Architecture at a glance:**

```
PLC/Sensor Drivers ──► NATS Bus ──► Pipeline (validate → enrich → aggregate)
                                        │
                                        ├──► DuckDB (time-series storage)
                                        ├──► Output Connectors (MQTT/Kafka/S3/cloud)
                                        ├──► Workflow Engine (DAG transforms)
                                        └──► FastAPI + React SPA (operator UI)
```

Key design choices:

- **Single process** — DuckDB is single-writer, so the API, pipeline, and storage share one process. Uvicorn handles graceful shutdown via SIGINT/SIGTERM.
- **Dual database** — SQLite for configuration and metadata; DuckDB for time-series analytics.
- **NATS internal bus** — All pipeline stages communicate via NATS subjects using Protobuf-serialized telemetry points.
- **YAML + browser-managed config** — Devices, connectors, and dashboards are seeded from YAML on first boot, then managed from the browser. The SQLite store becomes the source of truth.

---

## 2. Installation & Startup

### Prerequisites

- Python 3.11+
- NATS server (included in Docker Compose)
- Node.js 20+ (for frontend build, handled automatically in Docker)

### Option A: Docker Compose (recommended for production)

```bash
docker compose -f docker-compose.edge.yml up -d
```

This starts:
- **nats** — JetStream-enabled NATS server (256 MB memory limit)
- **runpilot** — The main application on port 8080 (bound to localhost)
- **sync-agent** — Cloud sync daemon (disabled by default)

The API is accessible at `http://localhost:8080`.

Network isolation:
- `plc-net` — internal bridge (no internet) for OT traffic
- `internal` — bridge between RunPilot and NATS
- `frontend` — exposed bridge for operator browsers
- `cloud` — bridge for sync-agent outbound traffic

### Option B: Local development with `uv`

```bash
# Install dependencies
uv sync

# Start with default config
./run.sh

# Or with a custom config file
./run.sh config/my-plant.yaml
```

This runs `uv run runpilot start -c <config>`.

### Option C: Direct CLI

```bash
pip install '.[ai,streams]'    # full feature set
runpilot start --config config/runpilot.yaml --api-port 8080
```

### CLI Commands

| Command | Description |
|---------|-------------|
| `runpilot start -c <path>` | Start all services |
| `runpilot validate-config <path>` | Validate a YAML config and report errors |
| `runpilot --version` | Show version |

### Validating configuration

Before deploying a new config, validate it:

```bash
runpilot validate-config config/runpilot.yaml
# → Config valid: 2 devices, 2 connectors, 1 workflows
```

This checks Pydantic schema validity, unique IDs, and that all workflow transform types exist.

---

## 3. Configuration Reference

Configuration is a single YAML file parsed by Pydantic v2 with strict validation. The canonical schema is in `src/runpilot/config/schema.py`.

### Top-level structure

```yaml
logging:       # Log level, format, optional file
devices:       # PLC/sensor connections (list)
connectors:    # Output sinks (list)
workflows:     # Data processing DAGs (list)
dashboards:    # UI dashboard layouts (list)
pipeline:      # NATS URL, batch window, aggregation windows
ai:            # LLM, embedding, anomaly, agent settings
security:      # Auth, RBAC, TLS, PLC write guards
sync:          # Cloud sync configuration
uns:           # Unified Namespace publisher
alarms:        # Auto-clear hysteresis, flood cap, escalation
```

### Logging

```yaml
logging:
  level: INFO          # DEBUG | INFO | WARNING | ERROR
  format: json         # "json" for production, "console" for dev
  file: null           # optional log file path
```

### Pipeline

```yaml
pipeline:
  nats_url: nats://localhost:4222
  batch_window_s: 1.0             # flush interval for batching
  aggregate_windows: [1m, 5m, 1h] # time windows for aggregation
```

### Full config example

See `config/runpilot.yaml` for a production-ready example with inline comments for every supported protocol, connector, and option.

---

## 4. Authentication & Security

### Authentication

RunPilot uses session-based authentication. On first boot, if no admin account exists, a random password is generated and logged:

```
admin_password_generated password=<random> msg="Set RUNPILOT_ADMIN_PASSWORD to avoid this. Change it now."
```

Set the `RUNPILOT_ADMIN_PASSWORD` environment variable to control the default admin password.

**Login flow:**
1. `POST /login` with `{"username": "admin", "password": "..."}`.
2. Response includes a `token` string. An `httponly` session cookie is also set.
3. All subsequent requests must include `Authorization: Bearer <token>` (or the cookie for SSE/GET).

**Brute-force protection:** After 5 failed login attempts from the same IP+username, the account is locked out for 5 minutes (HTTP 429).

**Disabling auth:** Set `security.auth_enabled: false` in config AND set `RUNPILOT_DANGER_NO_AUTH=1` env var. This is for development only and logs a critical warning.

### RBAC (Role-Based Access Control)

Four roles, each inheriting the permissions of the role below:

| Role | Permissions |
|------|------------|
| **viewer** | `view_dashboard`, `view_data` |
| **operator** | Above + `acknowledge_alarm` |
| **engineer** | Above + `modify_config`, `manage_workflows`, `manage_knowledge` |
| **admin** | All permissions (including `manage_users`, `plc_write`, `security_settings`) |

### Security configuration

```yaml
security:
  auth_enabled: true
  session_ttl_s: 3600             # session lifetime (1 hour)
  tls_cert: null                  # path to TLS cert (both cert and key required)
  tls_key: null                   # path to TLS private key
  audit_log_path: data/audit.db   # SQLite audit log
  plc_write_enabled: false        # global PLC write kill-switch
  plc_write_from_workflows: false # allow plc:{device}.{tag} workflow destinations
  plc_write_rate_limit: 5         # max writes/min/tag
  custom_code_enabled: true       # allow python_code workflow nodes
```

### Audit log

Every security-relevant action is recorded in an SQLite audit log:
- Login success/failure (with IP)
- Device/connector/workflow create/update/delete (with before/after snapshots)
- Alarm acknowledgements and escalations
- Config imports/exports
- Backups
- PLC writes

---

## 5. The Web Interface

The frontend is a React SPA served by the FastAPI backend. After login, the top navigation bar shows:

| Tab | Description | Role |
|-----|-------------|------|
| **Dashboards** | Configurable tile-based dashboards with live data | All |
| **Assets** | Digital twin / asset tree view | All |
| **Alarms** | Active and historical alarms with ack/shelve actions | All |
| **Workflows** | Workflow list, visual DAG builder, Code Studio | All (edit: engineer+) |
| **Devices** | PLC device management, tag browsing, CSV import | All (edit: engineer+) |
| **Users** | User management | Admin only |
| **System** | System health, metrics, backup, config export/import | All |

The **Kiosk** button (top right) launches a full-screen, auto-rotating dashboard view suitable for factory floor displays. Access it directly via `?kiosk=1` query parameter.

Viewers see all data but cannot edit. Operators can additionally acknowledge alarms and log downtime. Engineers can modify devices, workflows, and connectors. Admins have full control.

---

## 6. Devices & PLC Drivers

### Supported protocols

| Driver | PLC/Device | Default Port | Library |
|--------|-----------|-------------|---------|
| `opcua` | Any OPC-UA server | 4840 | asyncua |
| `modbus_tcp` | Modbus TCP devices | 502 | pymodbus |
| `modbus_rtu` | Modbus RTU over RS-485 | N/A (serial) | pymodbus |
| `s7` | Siemens S7-300/400/1200/1500 | 102 | pys7 |
| `ethernet_ip` | Allen-Bradley ControlLogix/CompactLogix | 44818 | pycomm3 |
| `melsec` | Mitsubishi Q/L/iQ-R (MC protocol) | Varies (required) | pymcprotocol |
| `fins` | Omron CJ/CS/NX (FINS/UDP) | 9600 | custom |
| `mqtt` | MQTT-publishing sensors/gateways | 1883 | aiomqtt |

### Device configuration

```yaml
devices:
  - id: plc-opcua-01              # unique identifier
    name: "Packaging Line OPC-UA"  # human-readable name
    driver: opcua                  # protocol type
    host: 192.168.1.10
    port: 4840                     # optional; defaults per protocol
    enabled: true
    byte_order: big                # big | little | big_word_swap | little_word_swap
    opcua_security_policy: Basic256Sha256  # OPC-UA specific
    extra: {}                      # driver-specific options (rack, slot, etc.)
    poll_groups:
      - name: fast
        interval_ms: 500           # minimum 100ms
        tags:
          - name: motor_speed
            address: "ns=2;s=Motor.Speed"
            data_type: float32
            unit: rpm
            deadband: 5.0          # absolute deadband (optional)
            scale_factor: 1.0      # value = raw * factor + offset
            scale_offset: 0.0
            writable: false        # must be true + plc_write_enabled for writes
```

### Tag addressing by protocol

| Protocol | Address format | Examples |
|----------|---------------|----------|
| OPC-UA | Node ID string | `ns=2;s=Motor.Speed`, `ns=2;i=1001` |
| Modbus TCP/RTU | Register number | `40001` (holding), `10001` (discrete input) |
| S7 | DB/M/I/Q addresses | `DB1,R40` (float), `M54.4` (bit) |
| EtherNet/IP | Symbolic tag names | `Program:Main.BottleCount`, `LineSpeed` |
| MELSEC | Device + address | `D100`, `M100` |
| FINS | Memory area + address | `DM100`, `DM200` |
| MQTT | topic or topic:jsonpath | `sensors/room1:$.data.temp` |

### Supported data types

`bool`, `uint16`, `int16`, `uint32`, `int32`, `float32`, `float64`

### Managing devices from the UI

1. **Devices** tab → **Add Device** or edit an existing one.
2. Fill in connection details; the form adapts to the selected driver type.
3. **Test Connection** performs a connect → health_check → disconnect cycle (10s timeout) without affecting the running driver.
4. **Save** persists to SQLite and hot-reloads the driver manager — no restart needed.

### Tag discovery

For browse-capable drivers (OPC-UA, EtherNet/IP), use **Browse Tags** to auto-discover available tags. For other protocols, use **CSV Import**:

```csv
name,address,data_type,scale_factor,unit,writable
motor_speed,40001,uint16,0.1,rpm,false
motor_temp,40002,float32,1.0,celsius,false
```

POST the CSV via the API: `POST /api/devices/{id}/tags/csv` with `{"csv": "...", "poll_group": "imported", "interval_ms": 1000}`.

---

## 7. Data Pipeline

The pipeline processes every reading through three stages:

```
raw.{device_id}.{tag_name}
  → ValidatorStage → validated.{device_id}.{tag_name}
    → EnricherStage → enriched.{device_id}.{tag_name}
      → AggregatorStage → aggregated.{window}.{tag_id}
```

### Stages

1. **Validator** — Checks data types, ranges, and quality flags. Drops invalid readings.
2. **Enricher** — Applies deadbands, scaling, unit conversions from tag config.
3. **Aggregator** — Buckets readings into configurable time windows (default: 1m, 5m, 1h) and computes min/max/mean/count.

### Wire format

Readings travel as Protobuf `TelemetryPoint` messages on NATS subjects. Each reading carries:
- `timestamp_utc` — UTC timestamp
- `tag_id` — Fully qualified tag identifier
- `value` — The reading value
- `raw_value` — Pre-scaling value
- `quality` — `good`, `uncertain`, or `bad`
- `unit` — Engineering unit string
- `data_type` — Original data type
- `device_id` — Source device
- `sequence` — Monotonic sequence number

### Recording

The `Recorder` subscribes to `enriched.>` and flushes batches to DuckDB at the configured `batch_window_s` interval. The `/metrics` endpoint exposes `runpilot_readings_recorded_total`.

### Health heartbeats

Each pipeline stage publishes health status to `_sys.health.{stage_id}` every 10 seconds.

---

## 8. Workflows & Transforms

Workflows are directed acyclic graphs (DAGs) of data transforms. They process batches of readings from specified sources and route results to destinations (output connectors or PLC write targets).

### Workflow configuration

```yaml
workflows:
  - id: temp-monitor
    name: "Temperature Monitoring"
    enabled: true
    sources:
      - "plc-opcua-01.motor_temp"  # device_id.tag_name
    transforms:
      - id: avg
        type: rolling_average
        params:
          window_size: 10
      - id: alert
        type: threshold_check
        inputs: [avg]              # references other transform ids
        params:
          hi: 85.0
          lo: 15.0
          severity: high
    destinations:
      - mqtt-out                   # connector id
    error_policy: skip_and_log     # skip_and_log | stop_workflow | use_last_good
```

### Error policies

| Policy | Behavior |
|--------|----------|
| `skip_and_log` | Log the error, pass input data through unchanged |
| `stop_workflow` | Raise the exception, halt the workflow |
| `use_last_good` | Use the last successful output from this transform |

### Built-in transforms

#### Data Processing

| Type | Description | Key Parameters |
|------|-------------|---------------|
| `unit_convert` | `value = value * factor + offset` | `factor` (1.0), `offset` (0.0) |
| `deadband_filter` | Drop readings changed less than deadband | `deadband` (required) |
| `rolling_average` | Sliding window average per tag | `window_size` (5) |
| `aggregate` | Collapse batch to min/max/mean/count | — |
| `interpolate` | Fill gaps (currently pass-through) | `max_gap_s` (60) |
| `rename` | Map tag IDs to new names | `mapping` (dict) |
| `expression` | Safe Python expression via simpleeval | `expression`, `where` |

#### Alerting & Quality

| Type | Description | Key Parameters |
|------|-------------|---------------|
| `threshold_check` | Alarm when value outside [lo, hi] | `lo`, `hi`, `severity` |
| `rate_of_change` | Alarm when \|dv/dt\| exceeds max_rate | `max_rate` (required) |
| `anomaly_detect` | Z-score + IQR, or Isolation Forest | `method` (stats\|isolation_forest), `zscore_threshold` (3.0), `severity` |

#### Statistical Process Control (SPC)

| Type | Description | Key Parameters |
|------|-------------|---------------|
| `spc_xbar_r` | Shewhart X-bar/R control chart | `subgroup_size` (5), `sigma_limit` (3.0) |
| `spc_ewma` | EWMA drift detection | `lambda` (0.2), `sigma_limit` (3.0) |
| `spc_cpk` | Rolling Cp/Cpk capability index | `usl` (required), `lsl` (required), `window` (100), `min_cpk` (1.33) |

#### AI & Code

| Type | Description | Key Parameters |
|------|-------------|---------------|
| `ai_analyze` | LLM analysis of batch statistics | `prompt`, `interval_s` (300), `raise_alarm` (false) |
| `python_code` | Custom Python in RestrictedPython sandbox | `code`, `timeout_s` (5) |
| `run_workflow` | Invoke another workflow as a sub-step | `workflow` (workflow id) |

### Visual workflow builder

The **Workflows** tab provides a drag-and-drop canvas for building DAGs:

1. **Workflow list** — Shows all workflows with status (enabled/disabled, readings in/out, alarms raised).
2. **New Workflow** or click an existing one to open the **Editor**.
3. Drag transform nodes from the palette on the left.
4. Connect nodes by dragging from output to input ports.
5. Click a node to configure its parameters in the right panel.
6. **Deploy** validates the DAG (cycle detection, unknown transforms, PLC write permissions) and hot-deploys.
7. **Auto-save** saves drafts locally so you don't lose work.

The palette also shows available devices/tags and connectors, with driver connection status.

### Workflow nesting

The `run_workflow` transform allows composing workflows. Nesting is limited to 8 levels deep (runtime backstop). Deploy-time cycle detection prevents circular references.

---

## 9. Code Studio (Custom Code)

Code Studio is a Colab-style notebook IDE for developing and testing custom transform code.

### Writing custom transforms

Custom code nodes use a `transform(readings, state)` function:

```python
def transform(readings, state):
    """
    readings: list of dicts, each {tag_id, device_id, value, timestamp,
              quality, unit} for one batch.
    state:    dict that persists across batches (counters, buffers, ...).

    Return a list of dicts. Attach an alarm by setting:
        r["alarm"] = {"severity": "high", "message": "..."}
    """
    for r in readings:
        r["value"] = r["value"] * 2
    return readings
```

### Sandbox restrictions

Code runs in a RestrictedPython sandbox with these constraints:

- **Allowed imports:** `math`, `statistics`, `json`, `datetime`, `time`, `re`, `collections`, `itertools`, `functools`
- **Timeout:** Configurable per node (default 5 seconds)
- **Output limit:** Max 10,000 readings per batch
- **No I/O:** No file, network, or OS access
- **No exec/eval:** Blocked by RestrictedPython
- **print is a no-op** inside nodes

The `security.custom_code_enabled` config flag is the global kill-switch. Deploying workflows with code nodes requires the `manage_workflows` permission (engineer+ role).

### AI-assisted code generation

In the workflow builder, click **"Write with AI"** on a `python_code` node to generate the transform body from a plain-English instruction. This uses the configured LLM provider.

---

## 10. Alarms

Alarms are raised by workflow transforms (threshold_check, rate_of_change, anomaly_detect, SPC nodes, or custom code) when they attach an `alarm` dict to a reading.

### Alarm properties

- **severity:** `critical`, `high`, `medium`, `low`, `info`
- **state:** `active` → `acknowledged` → `cleared`
- **category:** Optional (e.g., `anomaly`, `threshold`)
- **shelved:** Temporarily hidden from default views

### Alarm lifecycle

1. **Raised** — Transform attaches `r["alarm"] = {...}`. Alarm is created in state `active`.
2. **Acknowledged** — Operator confirms awareness. Requires `acknowledge_alarm` permission.
3. **Cleared** — Condition returns to normal. Configurable hysteresis (`alarms.auto_clear_batches`, default 3 consecutive in-range batches).
4. **Escalated** — Unacknowledged alarms matching the escalation policy are automatically bumped in severity.

### Shelving

Shelve an alarm to suppress it from default views for 1–480 minutes (max 8 hours):

```
POST /api/alarms/{alarm_id}/shelve
{"minutes": 60}
```

Shelving is cosmetic — the alarm keeps its state and reappears when the shelve expires.

### Flood suppression

`alarms.flood_rate_cap_per_min` (default 6) limits how many alarms per minute are created to prevent alarm floods during cascading failures.

### Escalation policy

```yaml
alarms:
  auto_clear_batches: 3
  flood_rate_cap_per_min: 6
  escalation:
    after_min: 15           # escalate after 15 minutes unacknowledged
    severities: [high, critical]  # only escalate these severities
    bump_to: critical       # escalated severity
    notify_connector: mqtt-out  # optional: push escalation event to connector
```

The escalation service checks every 30 seconds. It only escalates `active`, unacknowledged, unescalated, unshelved alarms.

---

## 11. Dashboards

Dashboards are configurable grids of live-data tiles.

### Tile types

| Type | Description | Required fields |
|------|-------------|----------------|
| `value` | Single live value with unit | `tag` (device_id.tag_name) |
| `sparkline` | Mini time-series chart | `tag` |
| `gauge` | Radial gauge with min/max | `tag` |
| `alarm_list` | Active alarms (optionally scoped to asset) | `asset_id` (optional) |
| `kpi_card` | KPI metric card (OEE, Cpk, etc.) | `asset_id`, `kpi` |

### Configuration

```yaml
dashboards:
  - id: main
    name: "Factory Overview"
    tiles:
      - id: t1
        type: value
        title: "Motor Speed"
        tag: "plc-opcua-01.motor_speed"
        layout: {x: 0, y: 0, w: 3, h: 2}
      - id: t2
        type: gauge
        title: "Temperature"
        tag: "plc-opcua-01.motor_temp"
        params: {min: 0, max: 120}
        layout: {x: 3, y: 0, w: 3, h: 2}
      - id: t3
        type: kpi_card
        title: "OEE"
        asset_id: "line-1"
        kpi: "oee"
        layout: {x: 6, y: 0, w: 3, h: 2}
```

Dashboards can be created and edited from the web UI. Layout changes are persisted to SQLite.

---

## 12. KPIs & Production

### Available KPIs

| KPI | Description |
|-----|-------------|
| `oee` | Overall Equipment Effectiveness (Availability x Performance x Quality) |
| `oee_availability` | Run time / wall time |
| `oee_performance` | Actual rate vs ideal rate per minute |
| `oee_quality` | Good units / total units |
| `power_avg` | Mean power consumption (kW) per window |
| `energy_kwh_1h` | Energy consumption rate (kWh/h) |
| `cp` | Process capability (spread) |
| `cpk` | Process capability (centering) |
| `health_score` | Asset health 0–100 (anomaly rate + vibration trend) |

### Production tracking

**Downtime (Andon):** Operators can log downtime events with one tap:

```
POST /api/downtime
{"equipment_id": "line-1", "category": "mechanical", "reason": "Belt replacement"}
```

Downtime events are associated with shifts for shift/daily reporting.

**Shift reports** and **daily production reports** aggregate downtime, output counts, and KPIs by time period.

---

## 13. Output Connectors

Connectors forward processed readings to external systems. All connectors use a buffered ring (configurable `buffer_size`, default 10,000) and support graceful backpressure.

### Supported connectors

| Type | Target | Extra dependency |
|------|--------|-----------------|
| `mqtt` | Any MQTT broker | — |
| `http_webhook` | HTTP/HTTPS endpoint | — |
| `kafka` | Kafka / Confluent / MSK / Redpanda / Azure Event Hubs (Kafka endpoint) | `[streams]` |
| `azure_eventhub` | Azure Event Hubs (native AMQP) | `[streams]` |
| `kinesis` | AWS Kinesis Data Streams | `[streams]` |
| `s3` | S3 / MinIO / R2 (gzipped JSONL batches) | `[streams]` |
| `azure_iot_hub` | Azure IoT Hub (device SAS auth) | `[streams]` |
| `gcp_pubsub` | Google Cloud Pub/Sub | `[streams]` |
| `timescale` | TimescaleDB / PostgreSQL | `[streams]` |
| `influxdb` | InfluxDB v2 | `[streams]` |
| `sparkplug_b` | Sparkplug B edge node (NBIRTH/NDATA) | — |

Install stream connectors with: `pip install 'runpilot[streams]'`

### Connector configuration examples

**MQTT (incl. AWS IoT Core via mTLS):**
```yaml
connectors:
  - id: mqtt-out
    type: mqtt
    mqtt:
      broker: 192.168.1.100
      port: 1883
      topic_template: "factory/{device_id}/{tag_name}"
      qos: 1
      # For AWS IoT Core:
      # broker: xxxx-ats.iot.eu-central-1.amazonaws.com
      # port: 8883
      # tls: true
      # tls_cert: /certs/device.pem.crt
      # tls_key: /certs/private.pem.key
      # tls_ca: /certs/AmazonRootCA1.pem
```

**Kafka (also covers Azure Event Hubs Kafka endpoint, Confluent, MSK):**
```yaml
  - id: kafka-out
    type: kafka
    kafka:
      bootstrap_servers: broker1:9092
      topic: factory-telemetry
      security_protocol: SASL_SSL     # for managed clusters
      sasl_mechanism: PLAIN
      sasl_password: "${KAFKA_SASL_PASSWORD}"
```

**S3/MinIO:**
```yaml
  - id: s3-archive
    type: s3
    s3:
      bucket: factory-archive
      prefix: "plant1/"
      region: eu-central-1
      max_batch_rows: 5000
      # endpoint_url: http://minio:9000  # for MinIO/R2
```

Connectors are managed from the **Devices** tab in the UI or via the REST API.

---

## 14. Unified Namespace (UNS)

The UNS publisher republishes asset-bound readings to a connector using ISA-95-style hierarchical topics:

```
{prefix}/enterprise/site/area/line/equipment/tag
```

### Configuration

```yaml
uns:
  enabled: true
  connector_id: mqtt-out           # which connector to publish through
  prefix: "acme/plant1"            # optional topic prefix
  flush_interval_s: 1.0
```

The UNS maps the asset tree maintained in the **Assets** tab to topic hierarchies automatically.

---

## 15. AI Features

AI features are optional. Install with `pip install 'runpilot[ai]'`.

### LLM providers

RunPilot supports multiple LLM providers with ordered fallback:

| API style | Covers |
|-----------|--------|
| `ollama` | Ollama (local models, default) |
| `openai` | OpenAI, Azure AI Foundry (serverless), Groq, DeepSeek, vLLM, LM Studio |
| `anthropic` | Anthropic, MiniMax (Anthropic-compatible endpoint) |
| `azure` | Azure OpenAI deployments |
| `litellm` | LiteLLM proxy (any backend) |

**Legacy single-provider config (simple):**
```yaml
ai:
  enabled: true
  llm:
    provider: ollama
    model: "phi3:mini"
    fallback_to_cloud: true
    cloud_provider: anthropic
    cloud_model: "claude-haiku-4-5"
```

**Multi-provider config (flexible):**
```yaml
ai:
  llm:
    providers:
      - id: local
        api_style: ollama
        model: phi3:mini
      - id: cloud
        api_style: anthropic
        model: claude-haiku-4-5
        api_key_env: ANTHROPIC_API_KEY
    chain: [local, cloud]    # fallback order
```

API keys are **always** referenced by environment variable name, never stored directly in config.

### AI agent

The AI agent provides a chat interface with tool-calling capabilities:

- **Query sensor data** — "What was the max temperature in the last hour?"
- **Acknowledge alarms** — "Acknowledge the motor overheat alarm" (with confirmation)
- **Analyze trends** — "Are there any anomalies on line 2?"
- **Knowledge search** — RAG over documents in the `knowledge/` directory

**Agent configuration:**
```yaml
ai:
  agent:
    enabled: true
    cloud_first: true            # cloud → local → rule-based fallback
    max_tool_iterations: 5       # max tool-calling loops per turn
    proactive_advisories: false  # enable unsolicited advice
    advisory_cooldown_s: 600     # minimum seconds between advisories
```

### Anomaly detection

Two modes, selectable per workflow node:

1. **Statistical (default):** Z-score + IQR detection per tag.
2. **Isolation Forest:** Trains an sklearn IsolationForest model per tag (requires `[ai]` extra; 100-sample warmup, refits every 100 samples).

### RAG (Retrieval-Augmented Generation)

Place documents (PDF, TXT, MD) in the `knowledge/` directory. On startup, RunPilot ingests them into a LanceDB vector store using sentence-transformers embeddings. The AI agent searches this store to answer questions about your plant's documentation.

```yaml
ai:
  embedding:
    model_name: all-MiniLM-L6-v2
    dimensions: 384
  vector_db_path: data/lancedb
  knowledge_dir: knowledge/
```

---

## 16. Cloud Sync

The sync agent replicates edge data to a cloud broker on a metered schedule, respecting bandwidth budgets for constrained edge networks.

```yaml
sync:
  enabled: false
  transport: mqtt
  broker: cloud-broker.example.com
  port: 8883
  tls: true
  sync_interval_s: 60
  queue_max_bytes: 1073741824       # 1 GB local queue
  bandwidth_budget_bytes_hr: 2097152 # 2 MB/hr
```

The sync agent runs as a separate process (`sync-agent` in Docker Compose) on the `cloud` network. It reads from the shared `runpilot-data` volume and publishes to the cloud broker.

---

## 17. Monitoring & Observability

### Health check

```
GET /health → {"status": "ok"}
```

The Docker health check hits this endpoint every 30 seconds.

### System status

```
GET /api/system
```

Returns a full snapshot: version, uptime, device states, connector health, workflow stats, active alarm count, and disk usage.

### Prometheus metrics

```
GET /metrics
```

Exposed metrics (Prometheus text format):

| Metric | Type | Description |
|--------|------|-------------|
| `runpilot_uptime_seconds` | gauge | Process uptime |
| `runpilot_alarms_active` | gauge | Count of active alarms |
| `runpilot_disk_free_bytes` | gauge | Free disk space |
| `runpilot_readings_recorded_total` | counter | Total readings written to DuckDB |
| `runpilot_device_connected{device, driver}` | gauge | 1 if connected, 0 otherwise |
| `runpilot_connector_ring_size{connector}` | gauge | Buffer ring occupancy |
| `runpilot_connector_failures{connector}` | gauge | Connector failure count |
| `runpilot_workflow_readings_in_total{workflow}` | counter | Readings entering workflow |
| `runpilot_workflow_readings_out_total{workflow}` | counter | Readings leaving workflow |
| `runpilot_workflow_alarms_raised_total{workflow}` | counter | Alarms raised by workflow |
| `runpilot_workflow_plc_writes_total{workflow}` | counter | PLC writes from workflow |

Configure Prometheus with a `bearer_token` in the scrape config (the endpoint is behind auth).

### Structured logging

RunPilot uses `structlog` for structured JSON logging:

```json
{"event": "runpilot.started", "api": "0.0.0.0:8080", "devices": 2, "connectors": 2}
```

Set `logging.format: console` for human-readable output during development.

---

## 18. Backup & Restore

### Manual backup

```
POST /api/system/backup
```

Creates timestamped backups of all SQLite databases (assets, auth, audit) in the `data/` directory. Requires `security_settings` permission (admin only).

### Config export/import

**Export** the current effective config as YAML:
```
GET /api/system/config/export
```

Secret values are masked in the export — secrets must remain in environment variables.

**Import** devices, connectors, and workflows from a YAML config:
```
POST /api/system/config/import
{"yaml": "..."}
```

Imported objects are merged into the store and hot-applied. Security, pipeline, and AI settings require a restart to change.

---

## 19. REST API Reference

All endpoints are prefixed per router. Auth required unless noted.

### Auth

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| POST | `/login` | None | Authenticate, get token |
| POST | `/logout` | Any | Invalidate session |
| GET | `/me` | Any | Current user info |

### Sensors

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| GET | `/api/sensors/live` | `view_data` | SSE stream of live readings (optional `?tags=a,b`) |
| GET | `/api/sensors/{tag_id}/history` | `view_data` | Historical data (`?start=...&end=...` ISO datetimes) |

### Alarms

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| GET | `/api/alarms` | `view_data` | List alarms (filters: `?state=`, `?severity=`, `?category=`, `?include_shelved=`) |
| POST | `/api/alarms/{id}/acknowledge` | `acknowledge_alarm` | Acknowledge an alarm |
| POST | `/api/alarms/{id}/shelve` | `acknowledge_alarm` | Shelve for N minutes |

### Devices

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| GET | `/api/devices` | `view_data` | List all devices with status |
| GET | `/api/devices/schemas` | `view_data` | Driver field schemas for UI forms |
| PUT | `/api/devices/{id}` | `modify_config` | Create/update device |
| DELETE | `/api/devices/{id}` | `modify_config` | Delete device |
| POST | `/api/devices/{id}/test` | `modify_config` | Test connection |
| POST | `/api/devices/{id}/browse` | `modify_config` | Browse tags (OPC-UA, EtherNet/IP) |
| POST | `/api/devices/{id}/tags/csv` | `modify_config` | Bulk CSV tag import |

### Workflows

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| GET | `/api/workflows` | `view_data` | List all workflows |
| GET | `/api/workflows/transforms` | `view_data` | Available transform types + param schemas |
| GET | `/api/workflows/{id}` | `view_data` | Get workflow detail |
| PUT | `/api/workflows/{id}` | `manage_workflows` | Create/update + deploy workflow |
| DELETE | `/api/workflows/{id}` | `manage_workflows` | Delete workflow |
| POST | `/api/workflows/{id}/enable` | `manage_workflows` | Enable workflow |
| POST | `/api/workflows/{id}/disable` | `manage_workflows` | Disable workflow |
| GET | `/api/palette` | `view_data` | Node palette (devices, tags, connectors) |

### KPIs

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| GET | `/api/kpi/defs` | `view_data` | KPI catalogue |
| GET | `/api/kpi/latest` | `view_data` | Latest KPI values (`?asset_id=`, `?kpi=`) |
| GET | `/api/kpi/range` | `view_data` | KPI time range (`?kpi=&asset_id=&start=&end=`) |

### Production

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| POST | `/api/downtime` | `acknowledge_alarm` | Log downtime event |

### System

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| GET | `/health` | None | Health check |
| GET | `/version` | None | Version info |
| GET | `/api/system` | `view_data` | Full system snapshot |
| GET | `/metrics` | `view_data` | Prometheus metrics |
| POST | `/api/system/backup` | `security_settings` | Backup SQLite DBs |
| GET | `/api/system/config/export` | `modify_config` | Export config as YAML |
| POST | `/api/system/config/import` | `modify_config` | Import config from YAML |

### Users

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| GET/POST/PUT/DELETE | `/api/users/...` | `manage_users` | User CRUD (admin only) |

### AI

| Method | Path | Permission | Description |
|--------|------|-----------|-------------|
| Various | `/api/ai/...` | Various | AI agent chat, knowledge upload, provider management |

---

## 20. Environment Variables

| Variable | Description |
|----------|-------------|
| `RUNPILOT_ADMIN_PASSWORD` | Default admin password (avoids random generation) |
| `RUNPILOT_DANGER_NO_AUTH` | Set to `1` to allow `auth_enabled: false` |
| `RUNPILOT_CORS_ORIGINS` | Comma-separated allowed CORS origins |
| `ANTHROPIC_API_KEY` | API key for Anthropic LLM provider |
| `OPENAI_API_KEY` | API key for OpenAI provider |
| `INFLUXDB_TOKEN` | InfluxDB API token |
| `MQTT_PASSWORD` | MQTT broker password |
| `HTTP_WEBHOOK_TOKEN` | HTTP webhook Authorization header |
| `KAFKA_SASL_PASSWORD` | Kafka SASL password |
| `EVENTHUB_CONNECTION_STRING` | Azure Event Hubs connection string |
| `AZURE_IOT_DEVICE_KEY` | Azure IoT Hub device SAS key |
| `TIMESCALE_DSN` | TimescaleDB connection DSN |
| `GOOGLE_APPLICATION_CREDENTIALS` | GCP service account key file path |

Note: Connector secrets in YAML use `${VAR_NAME}` syntax for environment variable substitution. LLM API keys use the `api_key_env` field to reference the env var by name.

---

## 21. Troubleshooting

### NATS connection failures

RunPilot retries NATS connection 30 times with 2-second intervals on startup. If NATS is unreachable after all retries:
- Verify NATS is running: `docker compose -f docker-compose.edge.yml ps nats`
- Check the NATS URL in config matches the service name: `nats://nats:4222` (Docker) or `nats://localhost:4222` (local)

### Device connection issues

1. Use **Test Connection** in the Devices UI — it uses a temporary driver instance.
2. Check that the PLC is reachable from the RunPilot host: `ping <host>`.
3. For OPC-UA, verify the security policy matches the server config.
4. For S7 (Siemens), ensure "Optimized block access" is OFF and GET/PUT is enabled in TIA Portal protection settings.
5. For MELSEC, the port is mandatory — use the value configured in GX Works.

### Workflow deploy failures

The deploy endpoint validates:
- All transform types exist in the registry
- No cycles in the DAG (Kahn's algorithm)
- All input references resolve to other transform IDs
- `python_code` nodes compile under RestrictedPython
- PLC write destinations require `plc_write_from_workflows`, `plc_write` permission, the device/tag must exist, and the tag must be marked `writable`

### No data showing in dashboard

1. Check device status: **Devices** tab → connection state should be `connected`.
2. Check **System** tab → `readings_recorded_total` should be incrementing.
3. Verify the dashboard tile's `tag` matches `{device_id}.{tag_name}` exactly.
4. Open the SSE stream manually: `GET /api/sensors/live` and watch for reading events.

### AI features not working

- Verify `ai.enabled: true` in config.
- For local models (Ollama): ensure Ollama is running and the model is pulled.
- For cloud providers: check the API key env var is set.
- The `[ai]` extra must be installed: `pip install 'runpilot[ai]'`.
- Check logs for `rag.startup_ingest_skipped` warnings.

### High memory usage

- DuckDB and the connector ring buffers are the main memory consumers.
- Reduce `buffer_size` on connectors if memory is tight.
- Set Docker memory limits (default 1536 MB for RunPilot).
- The `aggregate_windows` config adds DuckDB tables per window — remove unnecessary windows.

### Modbus RTU (serial) in Docker

Map the USB-RS485 adapter through to the container:
```yaml
services:
  runpilot:
    devices:
      - /dev/ttyUSB0:/dev/ttyUSB0
```
