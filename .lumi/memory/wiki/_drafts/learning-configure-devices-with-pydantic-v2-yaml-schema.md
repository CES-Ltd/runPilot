---
created_at: 2026-07-08T14:40:38.898473+00:00
created_by_agent: memory-semantic-extractor
evidence_session: null
confidence: medium
promoted_at: null
description: Configure devices with Pydantic v2 + YAML schema
evidence_episode_ids:
- cc1307f84fa9d716
- 3c48daa872145dc4
model: claude-haiku-4-5
source: semantic_extractor
---
# Configure devices with Pydantic v2 + YAML schema

Device configuration is defined in `src/runpilot/config/schema.py` using Pydantic v2 with YAML loading support. This provides validation and serialization without custom loaders. Configuration is loaded from YAML files at startup via Click CLI entry point.

---

*Distilled from episodes: cc1307f84fa9d716, 3c48daa872145dc4*
