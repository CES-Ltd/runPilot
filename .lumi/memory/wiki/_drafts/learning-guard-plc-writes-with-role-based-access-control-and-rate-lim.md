---
created_at: 2026-07-08T14:40:38.898788+00:00
created_by_agent: memory-semantic-extractor
evidence_session: null
confidence: medium
promoted_at: null
description: Guard PLC writes with role-based access control and rate limiting
evidence_episode_ids:
- 3c48daa872145dc4
model: claude-haiku-4-5
source: semantic_extractor
---
# Guard PLC writes with role-based access control and rate limiting

All PLC write operations pass through security layer (`src/runpilot/security/__init__.py`) with role-based permission checks and per-tag rate limits. Authentication uses bcrypt with session TTL. Immutable SQLite audit log tracks all writes.

This prevents unauthorized or rapid-fire control commands from halting factory operations.

---

*Distilled from episodes: 3c48daa872145dc4*
