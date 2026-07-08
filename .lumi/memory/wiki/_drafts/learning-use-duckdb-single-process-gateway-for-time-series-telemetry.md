---
created_at: 2026-07-08T14:40:38.898584+00:00
created_by_agent: memory-semantic-extractor
evidence_session: null
confidence: medium
promoted_at: null
description: Use DuckDB single-process gateway for time-series telemetry
evidence_episode_ids:
- 3c48daa872145dc4
model: claude-haiku-4-5
source: semantic_extractor
---
# Use DuckDB single-process gateway for time-series telemetry

Time-series telemetry storage uses DuckDB in single-process gateway pattern (not multi-process or external database). This keeps the edge compute footprint minimal while providing time-series capabilities.

Database setup: `src/runpilot/db/__init__.py`.

---

*Distilled from episodes: 3c48daa872145dc4*
