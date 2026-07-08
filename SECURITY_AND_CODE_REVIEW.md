# RunPilot — Consolidated Security & Code Review Implementation Plan

**Date:** 2026-07-08
**Sources:** Parallel code review + SCADA security audit of all 65 source files
**Total unique findings:** 82 (deduplicated across both reviews)

---

## How to use this document

Each item is a concrete task. Grouped into implementation phases ordered by
risk. Within each phase, items are independent and can be parallelized.
Severity tags: `CRITICAL` `HIGH` `MEDIUM` `LOW`.

---

## Phase 1 — Stop the Bleeding (CRITICAL + safety-critical HIGH)

These must be fixed before any production deployment. Several are
exploitable by anyone with network access to the edge device.

### 1.1 Replace `eval()` with safe expression evaluator — `CRITICAL`
- **File:** `src/runpilot/pipeline/enricher.py:70`
- **Problem:** `eval(expr, {"__builtins__": {}}, ns)` on config-supplied expressions. The `__builtins__: {}` sandbox is trivially escaped via `().__class__.__bases__[0].__subclasses__()` → RCE.
- **Fix:** Replace with `simpleeval.simple_eval(expr, names=ns)`. Add `simpleeval` to deps. Only arithmetic + variable refs needed.
- **Test:** Add test with malicious expression confirming it raises.

### 1.2 Fix authentication bypass via path normalization — `CRITICAL`
- **File:** `src/runpilot/security/middleware.py:19,30`
- **Problem:** `PUBLIC_PATHS` uses exact string match. Trailing slashes (`/api/alarms/`), double slashes (`//health`), URL-encoded paths bypass auth.
- **Fix:** Normalize `request.url.path` (strip trailing `/`, collapse `//`, decode `%2F`) before checking. Or switch to FastAPI `Depends()` for auth instead of middleware path matching.
- **Test:** Add tests for `/health/`, `//health`, `/api/alarms/` all requiring auth.

### 1.3 Fix authentication timing attack — `CRITICAL`
- **File:** `src/runpilot/security/auth.py:96-101`
- **Problem:** Missing user → instant return. Valid user → bcrypt (~200ms). Attacker enumerates usernames by timing.
- **Fix:** When user not found, still run `bcrypt.checkpw(password.encode(), DUMMY_HASH)` to equalize timing.
- **Test:** Verify both paths take similar time (within 2x).

### 1.4 Enforce RBAC on all API routes — `CRITICAL`
- **Files:** `src/runpilot/api/routes/assets.py`, `sensors.py`, `alarms.py`
- **Problem:** No route checks `require_permission()`. Any authenticated user (even `viewer`) can access everything. `require_permission` is dead code.
- **Fix:** Add `Depends(require_permission(Permission.view_data))` to read routes, `Permission.manage_alarms` to alarm ack.
- **Test:** Add negative RBAC tests — viewer denied alarm ack, unauthenticated denied sensor data.

### 1.5 Remove or safeguard `auth_enabled: false` toggle — `CRITICAL`
- **File:** `src/runpilot/api/app.py:35`, `src/runpilot/config/schema.py`
- **Problem:** Config flag disables ALL auth on ALL endpoints. Config tamper or misconfiguration = full SCADA access.
- **Fix:** Remove the toggle. If kept for dev, require env var `RUNPILOT_DANGER_NO_AUTH=1` + log CRITICAL warning on startup.

### 1.6 Wire WriteGuard into driver write path — `HIGH`
- **Files:** `src/runpilot/drivers/modbus.py:254`, `opcua.py:281`
- **Problem:** `write_tag()` checks only device-level `write_enabled` flag. Never invokes `WriteGuard` (RBAC + rate limiting). No user identity checked.
- **Fix:** `write_tag()` must accept a `user_id` parameter, call `WriteGuard.authorize_write()`, and raise on denial. Make WriteGuard raise exceptions instead of returning bool.

### 1.7 Add value validation on PLC writes — `HIGH`
- **Files:** `src/runpilot/drivers/modbus.py:254`, `opcua.py:281`
- **Problem:** `write_tag(value: Any)` with zero validation. Arbitrary values go directly to PLC. Can damage equipment.
- **Fix:** Check value against tag's `min_value`/`max_value` (add to TagConfig if missing). Add rate-of-change limit check (field exists in SensorMeta but is never used).

### 1.8 Add audit logging for alarm acknowledgment — `HIGH`
- **File:** `src/runpilot/api/routes/alarms.py:36-62`
- **Problem:** Alarm ack is ISA-18.2 safety-critical action. Not recorded in audit log.
- **Fix:** Add `request.app.state.audit.log_event("alarm_ack", user_id=..., alarm_id=...)` after successful ack.

### 1.9 Use Alarm model's state machine in ack route — `HIGH`
- **File:** `src/runpilot/api/routes/alarms.py:47-61`
- **Problem:** Route manually checks state and writes SQL, bypassing `Alarm.transition()` and its `VALID_TRANSITIONS` map.
- **Fix:** Load alarm into `Alarm` model, call `alarm.transition(AlarmState.acknowledged)`, persist. Also fix `VALID_TRANSITIONS` to prevent `active → cleared` without acknowledgment.

### 1.10 Add SIGTERM handler for graceful shutdown — `HIGH`
- **File:** `src/runpilot/cli.py:48-58`
- **Problem:** Only `KeyboardInterrupt` (SIGINT) handled. Docker/K8s send SIGTERM. Process killed mid-write → DB corruption.
- **Fix:** Add `loop.add_signal_handler(signal.SIGTERM, ...)` in `_run()`.

---

## Phase 2 — Async & Reliability (event loop blockers, silent failures)

### 2.1 Move SQLite calls off the event loop — `HIGH`
- **Files:** `src/runpilot/security/auth.py` (all methods), `audit.py:48-59`, `middleware.py:39`, `api/routes/alarms.py:32,42,53`
- **Problem:** Synchronous SQLite in async handlers blocks event loop. SSE heartbeats drop, concurrent requests stall.
- **Fix:** Wrap all SQLite calls in `await asyncio.to_thread(...)`. Or migrate to `aiosqlite`. Add `check_same_thread=False`.

### 2.2 Make driver callbacks async — `HIGH`
- **File:** `src/runpilot/drivers/manager.py:40,165-166`
- **Problem:** `_callbacks: list[Callable[[TagReading], None]]` — sync callbacks invoked in async poll loop.
- **Fix:** Change type to `Callable[[TagReading], Awaitable[None]]`, use `await cb(reading)`.

### 2.3 Add error handling to pipeline flush/health loops — `HIGH`
- **File:** `src/runpilot/pipeline/orchestrator.py:86-105`
- **Problem:** `_flush_loop` and `_health_loop` are fire-and-forget tasks. Any exception kills them permanently with no log.
- **Fix:** Wrap loop bodies in `try/except Exception: log.exception(...)`.

### 2.4 Add error handling to NATS message callbacks — `HIGH`
- **File:** `src/runpilot/pipeline/orchestrator.py:64-84`
- **Problem:** `ParseFromString` failure or `process()` exception propagates into NATS client, potentially losing subsequent messages.
- **Fix:** Wrap each callback body in `try/except` with structured logging.

### 2.5 Log exceptions in driver connect/poll loops — `HIGH`
- **File:** `src/runpilot/drivers/manager.py:117-118,167-168`
- **Problem:** `except Exception: pass` — zero observability into why devices stop reporting.
- **Fix:** Replace with `except Exception: log.exception("driver_error", device_id=...)`.

### 2.6 Add timeout to NATS drain on shutdown — `MEDIUM`
- **File:** `src/runpilot/pipeline/bus.py:82-84`
- **Problem:** `await self._nc.drain()` blocks indefinitely if NATS unresponsive.
- **Fix:** `await asyncio.wait_for(self._nc.drain(), timeout=5.0)`.

### 2.7 Add reconnection logic to MQTT connector — `MEDIUM`
- **File:** `src/runpilot/connectors/mqtt.py:44-61`
- **Problem:** Any exception in MQTT loop sets DEGRADED and task exits permanently. No reconnection.
- **Fix:** Add exponential backoff reconnection loop around the connection context manager.

### 2.8 Cap aggregator bucket memory — `HIGH`
- **File:** `src/runpilot/pipeline/aggregator.py:41`
- **Problem:** `_buckets` grows unboundedly if flush loop dies. ~80KB/sec at 1000 tags.
- **Fix:** Add max-values-per-bucket cap. Drop oldest on overflow with warning log.

---

## Phase 3 — Data Integrity & Input Validation

### 3.1 Fix protobuf non-numeric value handling — `HIGH`
- **File:** `src/runpilot/pipeline/bus.py:33-36`
- **Problem:** Non-numeric `r.value` silently becomes 0.0 in protobuf. Consumers can't distinguish real zero from dropped value.
- **Fix:** Add `string_value` field to proto schema, or a `value_type` enum. Set flag when coercion fails.

### 3.2 Handle BAD-quality readings in aggregator — `MEDIUM`
- **File:** `src/runpilot/pipeline/validator.py:31-72`, `aggregator.py`
- **Problem:** Validator flags BAD but never drops. BAD values with extreme readings corrupt aggregate statistics.
- **Fix:** Aggregator should skip readings with `quality == Quality.BAD`.

### 3.3 Validate sensor history date inputs — `MEDIUM`
- **File:** `src/runpilot/api/routes/sensors.py:27-42`
- **Problem:** `datetime.fromisoformat()` on raw input → unhandled 500 on bad input. No `start < end` check, no max range.
- **Fix:** Try/except ValueError → 400. Validate `start < end`. Cap range to 30 days.

### 3.4 Add login request validation — `MEDIUM`
- **File:** `src/runpilot/api/routes/auth.py:14-27`
- **Problem:** Raw `request.json()` with `.get()`. No Pydantic model, no size limit. Malformed JSON → 500.
- **Fix:** Create `LoginRequest(BaseModel)` with `username: str = Field(max_length=128)`, `password: str = Field(max_length=256)`.

### 3.5 Add password complexity enforcement — `HIGH`
- **File:** `src/runpilot/security/auth.py:73-91`
- **Problem:** `create_user` accepts empty passwords.
- **Fix:** Minimum 12 chars for SCADA. Add `_validate_password()`.

### 3.6 Validate connector config sub-type matching — `MEDIUM`
- **File:** `src/runpilot/config/schema.py:114-121`
- **Problem:** `ConnectorConfig(type=mqtt, mqtt=None)` passes validation → runtime crash.
- **Fix:** Add `@model_validator(mode="after")` ensuring matching sub-config is populated.

### 3.7 Add port range validation — `MEDIUM`
- **File:** `src/runpilot/config/schema.py:84`
- **Fix:** `port: int = Field(ge=1, le=65535)`.

### 3.8 Validate TLS cert/key pair — `MEDIUM`
- **File:** `src/runpilot/config/schema.py:186-188`
- **Fix:** Model validator: both `tls_cert` and `tls_key` must be set, or neither.

### 3.9 Add workflow ID uniqueness validation — `MEDIUM`
- **File:** `src/runpilot/config/schema.py:231-259`
- **Fix:** Same pattern as device/connector duplicate validators.

### 3.10 Fix Modbus address edge cases — `MEDIUM`
- **File:** `src/runpilot/drivers/modbus.py:37-43`
- **Problem:** Address "40000" → `offset=-1`. Guard only on FC 1.
- **Fix:** Validate address range per FC. Reject out-of-range.

### 3.11 Fix Modbus 32-bit write truncation — `MEDIUM`
- **File:** `src/runpilot/drivers/modbus.py:263-269`
- **Problem:** `write_register` writes one 16-bit register for float32/int32 tags. Silently truncates.
- **Fix:** Use `write_registers` (plural) for 32-bit types.

### 3.12 Guard Modbus scale_factor division by zero — `MEDIUM`
- **File:** `src/runpilot/drivers/modbus.py:266`
- **Fix:** Check `scale_factor != 0` before division.

### 3.13 Enforce timezone on production model datetimes — `MEDIUM`
- **File:** `src/runpilot/models/production.py:19-20,26-27`
- **Problem:** Naive datetimes mixed with aware → `TypeError` in OEE calculation.
- **Fix:** Use `datetime` with `tzinfo` required via validator, or default to UTC.

### 3.14 Sanitize backup/restore paths — `HIGH`
- **File:** `src/runpilot/sync/daemon.py:175-201`
- **Problem:** `label` interpolated into file path with no sanitization. Path traversal possible.
- **Fix:** Validate label is alphanumeric + dashes only. Resolve and check path stays within backup dir.

---

## Phase 4 — Security Hardening

### 4.1 Hash session tokens in database — `HIGH`
- **File:** `src/runpilot/security/auth.py:151-183`
- **Problem:** Tokens stored plaintext. DB compromise = all sessions.
- **Fix:** Store `hashlib.sha256(token.encode()).hexdigest()`. Hash on lookup too.

### 4.2 Add brute-force protection — `HIGH`
- **File:** `src/runpilot/api/routes/auth.py`
- **Fix:** In-memory counter per IP/username. Lock out after 5 failures for 5 min. Log failed attempts to audit.

### 4.3 Add failed-login audit logging — `MEDIUM`
- **File:** `src/runpilot/api/routes/auth.py`
- **Fix:** Log success + failure to audit. Include IP, username, timestamp.

### 4.4 Add session invalidation on password/role change — `MEDIUM`
- **File:** `src/runpilot/security/auth.py`
- **Fix:** `DELETE FROM sessions WHERE user_id = ?` on password change, role change, or explicit revocation.

### 4.5 Add expired session cleanup — `MEDIUM`
- **File:** `src/runpilot/security/auth.py`
- **Fix:** `purge_expired()` method, called every 10 min from a background task.

### 4.6 Protect NATS with authentication — `HIGH`
- **Files:** `docker-compose.edge.yml:17`, `src/runpilot/pipeline/bus.py`
- **Problem:** NATS runs unauthenticated. Any process on Docker internal network can inject telemetry.
- **Fix:** Add NATS auth config. Use token or nkey auth. Add subject ACLs.

### 4.7 Set OPC-UA private key file permissions — `MEDIUM`
- **File:** `src/runpilot/drivers/opcua.py:59-66`
- **Fix:** `os.chmod(key_path, 0o600)` after writing. Consider encrypting with passphrase from env var.

### 4.8 Use absolute cert paths for OPC-UA — `MEDIUM`
- **File:** `src/runpilot/drivers/opcua.py:133`
- **Fix:** Use config-driven absolute path instead of relative `Path("certs")`.

### 4.9 Add CSRF protection — `MEDIUM`
- **File:** `src/runpilot/security/middleware.py:50-54`
- **Fix:** Set `SameSite=Strict` on session cookies. Or add CSRF token header.

### 4.10 Add global exception handler — `MEDIUM`
- **File:** `src/runpilot/api/app.py`
- **Fix:** `@app.exception_handler(Exception)` returning generic 500. No stack traces in response.

### 4.11 Remove OpenAPI docs from PUBLIC_PATHS in production — `MEDIUM`
- **File:** `src/runpilot/security/middleware.py:19`
- **Fix:** Only expose `/docs` when `debug: true` in config.

### 4.12 Add CORS middleware — `MEDIUM`
- **File:** `src/runpilot/api/app.py`
- **Fix:** Add `CORSMiddleware` with explicit allowed origins from config.

### 4.13 Sanitize MQTT topic templates — `MEDIUM`
- **File:** `src/runpilot/connectors/mqtt.py:49-52`
- **Problem:** `format_map(item)` — MQTT wildcards (`+`, `#`, `/`) in values not sanitized.
- **Fix:** Strip/reject MQTT special chars from interpolated values.

### 4.14 Use SecretStr for MQTT passwords — `MEDIUM`
- **File:** `src/runpilot/config/schema.py:96-104`
- **Fix:** `password: SecretStr | None = None`. Prevents accidental logging/serialization.

### 4.15 Set database file permissions — `MEDIUM`
- **Files:** `src/runpilot/security/auth.py:50`, `audit.py:46`
- **Fix:** `os.chmod(db_path, 0o600)` after creation.

---

## Phase 5 — Docker & Deployment Hardening

### 5.1 Run container as non-root — `MEDIUM`
- **File:** `Dockerfile`
- **Fix:** Add `RUN adduser --system runpilot` + `USER runpilot`.

### 5.2 Add Docker security options — `MEDIUM`
- **File:** `docker-compose.edge.yml`
- **Fix:** Add `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `read_only: true` where feasible.

### 5.3 Bind web API to internal network only — `MEDIUM`
- **File:** `docker-compose.edge.yml:51-53`
- **Fix:** Bind to `127.0.0.1:8000` or frontend network only, not `0.0.0.0`.

### 5.4 Pin Docker image digests — `LOW`
- **Files:** `Dockerfile:1`, `docker-compose.edge.yml:17`
- **Fix:** Use `python:3.11-slim@sha256:...` and `nats:2@sha256:...`.

### 5.5 Add Docker health checks — `LOW`
- **Fix:** `HEALTHCHECK CMD curl -f http://localhost:8000/health || exit 1`.

### 5.6 Enable TLS on web API — `HIGH`
- **File:** `docker-compose.edge.yml`
- **Fix:** Add `--ssl-keyfile` and `--ssl-certfile` to uvicorn command. Or terminate TLS at reverse proxy.

### 5.7 Enable MQTT TLS — `HIGH`
- **File:** `src/runpilot/connectors/mqtt.py`
- **Fix:** Add `tls_context` from config when `tls_cert` is set.

---

## Phase 6 — Observability & Cleanup

### 6.1 Implement file logging handler — `HIGH`
- **File:** `src/runpilot/logging.py:13-55`
- **Problem:** `LoggingConfig.file` defined in schema but `setup_logging()` never creates a file handler.
- **Fix:** Add `FileHandler` when `cfg.file` is set.

### 6.2 Log OPC-UA subscription fallback — `LOW`
- **File:** `src/runpilot/drivers/opcua.py:154-171`
- **Fix:** `log.warning("opcua.subscription_failed", reason=str(e), fallback="polling")`.

### 6.3 Remove dead code in create_session — `LOW`
- **File:** `src/runpilot/security/auth.py:153-159`
- **Fix:** Remove overwritten datetime construction (lines 154-159).

### 6.4 Fix global sequence counters — `LOW`
- **Files:** `src/runpilot/drivers/modbus.py:19-25`, `opcua.py:19-25`
- **Fix:** Replace with `itertools.count()`. Consider per-driver instance counters.

### 6.5 Prune WriteGuard write_counts dict — `LOW`
- **File:** `src/runpilot/security/write_guard.py:23,52-63`
- **Fix:** Prune keys older than 2x the rate window on each check.

### 6.6 Add hot-reload for modified devices — `LOW`
- **File:** `src/runpilot/drivers/manager.py:70-95`
- **Problem:** Handles additions/removals but not modifications.
- **Fix:** Compare config hash, reconnect on change.

---

## Phase 7 — Test Coverage Gaps

### 7.1 Add `test_connectors.py` — `HIGH`
- ConnectorManager ring buffer, spill-to-SQLite, state machine, MQTTConnector, HTTPConnector — zero coverage on complex logic.

### 7.2 Add `test_db.py` — `HIGH`
- AssetDB recursive CTE `get_path()`, DuckDB `time_bucket`/`FIRST`/`LAST`, downsample — zero coverage.

### 7.3 Add `test_cli.py` — `MEDIUM`
- Use Click's `CliRunner`.

### 7.4 Add `test_logging.py` — `MEDIUM`
- Would catch the missing file handler bug.

### 7.5 Add auth middleware bypass tests — `MEDIUM`
- Trailing slashes, double slashes, URL-encoded paths.

### 7.6 Add negative RBAC tests — `MEDIUM`
- Viewer denied alarm ack, operator denied user management.

### 7.7 Add expired session test — `LOW`
- Verify expired session returns None from `validate_session`.

### 7.8 Add Modbus 32-bit write test — `LOW`

### 7.9 Add SensorMeta/Thresholds model tests — `LOW`

---

## Summary

| Phase | Items | Severity Focus | Effort Estimate |
|-------|-------|---------------|-----------------|
| 1. Stop the Bleeding | 10 | CRITICAL + safety HIGH | 2-3 days |
| 2. Async & Reliability | 8 | HIGH | 1-2 days |
| 3. Data Integrity | 14 | HIGH + MEDIUM | 2-3 days |
| 4. Security Hardening | 15 | HIGH + MEDIUM | 2-3 days |
| 5. Docker & Deployment | 7 | MEDIUM | 1 day |
| 6. Observability & Cleanup | 6 | LOW-HIGH | 1 day |
| 7. Test Coverage | 9 | MEDIUM | 2-3 days |
| **Total** | **69** | | **~12-16 days** |

## Positive Findings (no action needed)

- YAML uses `yaml.safe_load()` — no deserialization attacks
- All SQLite queries use parameterized `?` placeholders — no SQL injection in DB layer
- Session tokens use `secrets.token_urlsafe(32)` — adequate entropy
- `delete_user()` properly cascades to sessions
- Docker Compose uses 4-zone network isolation (plc-net, internal, frontend, cloud)
- Resource limits (CPU/memory) set on all Docker services
- bcrypt for password hashing (correct algorithm choice)
