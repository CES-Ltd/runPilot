---
created_at: 2026-07-08T14:40:38.898689+00:00
created_by_agent: memory-semantic-extractor
evidence_session: null
confidence: medium
promoted_at: null
description: 'Implement connector buffering: in-memory → SQLite → backoff retry'
evidence_episode_ids:
- 3c48daa872145dc4
model: claude-haiku-4-5
source: semantic_extractor
---
# Implement connector buffering: in-memory → SQLite → backoff retry

Output connectors (MQTT, HTTP) use 3-tier buffering when downstream is unavailable: (1) in-memory deque for fast writes, (2) SQLite spillover when memory fills, (3) exponential backoff state machine for retry. This prevents message loss on network failures.

Implementation: `src/runpilot/connectors/base.py`, `src/runpilot/drivers/manager.py`.

---

*Distilled from episodes: 3c48daa872145dc4*
