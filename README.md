# RunPilot

Edge-compute SCADA platform for smart factories.

## Quick start

```bash
# install (requires Python 3.11+)
uv sync --all-extras

# run
./run.sh

# or manually
runpilot start -c config/runpilot.yaml
```

## Tests

```bash
uv run pytest
```

## Architecture

RunPilot runs on edge hardware (RPi 4/5, Jetson, industrial PCs) and connects to PLCs via Modbus TCP and OPC-UA. Data flows through a validate → enrich → aggregate pipeline, stores locally in SQLite + DuckDB + LanceDB, and syncs to cloud when connected.

```
PLC ──► Drivers ──► Pipeline ──► Connectors ──► Cloud
  (Modbus/OPC-UA)  (validate/    (MQTT/HTTP)   (store-and-forward)
                    enrich/agg)
                       │
                    DuckDB (time-series)
                    SQLite (config/auth/audit)
                    LanceDB (vectors/AI)
```

### Modules

| Module | Path | Purpose |
|--------|------|---------|
| Config | `src/runpilot/config/` | YAML schema, validation, device config |
| Drivers | `src/runpilot/drivers/` | Modbus TCP, OPC-UA, connection manager with backoff |
| Models | `src/runpilot/models/` | ISA-95 assets, alarm state machine, OEE |
| Pipeline | `src/runpilot/pipeline/` | Validator, enricher, aggregator, protobuf bus |
| Security | `src/runpilot/security/` | bcrypt auth, RBAC, audit log, PLC write guard |
| Workflow | `src/runpilot/workflow/` | YAML DAG engine, 8 built-in transforms |
| AI | `src/runpilot/ai/` | Anomaly detection, LLM fallback chain, RAG |
| API | `src/runpilot/api/` | FastAPI + SSE, auth middleware |
| Edge | `src/runpilot/edge/` | Bandwidth governor, retention, watchdog, HW profiles |
| Sync | `src/runpilot/sync/` | Store-and-forward queue, delta sync, backup/restore |
| Connectors | `src/runpilot/connectors/` | MQTT, HTTP push, ring buffer + WAL |

## Docker

```bash
docker compose -f docker-compose.edge.yml up
```

## License

MIT
