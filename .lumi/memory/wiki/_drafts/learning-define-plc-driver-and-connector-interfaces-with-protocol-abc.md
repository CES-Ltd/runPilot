---
created_at: 2026-07-08T14:40:38.898351+00:00
created_by_agent: memory-semantic-extractor
evidence_session: null
confidence: medium
promoted_at: null
description: Define PLC driver and connector interfaces with Protocol/ABC
evidence_episode_ids:
- cc1307f84fa9d716
- 3c48daa872145dc4
model: claude-haiku-4-5
source: semantic_extractor
---
# Define PLC driver and connector interfaces with Protocol/ABC

All PLC drivers and output connectors must implement Protocol or ABC base classes for contract enforcement and extensibility. This enables duck typing while preventing interface drift.

Base files: `src/runpilot/drivers/base.py`, `src/runpilot/connectors/base.py`. Concrete implementations: Modbus TCP with register batching (`drivers/modbus.py`), OPC-UA with subscriptions + polling fallback (`drivers/opcua.py`).

---

*Distilled from episodes: cc1307f84fa9d716, 3c48daa872145dc4*
