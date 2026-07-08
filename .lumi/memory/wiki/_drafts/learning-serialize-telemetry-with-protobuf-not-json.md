---
created_at: 2026-07-08T14:40:38.897963+00:00
created_by_agent: memory-semantic-extractor
evidence_session: null
confidence: medium
promoted_at: null
description: Serialize telemetry with Protobuf, not JSON
evidence_episode_ids:
- cc1307f84fa9d716
- 3c48daa872145dc4
model: claude-haiku-4-5
source: semantic_extractor
---
# Serialize telemetry with Protobuf, not JSON

All telemetry messages in the pipeline use Protobuf (not JSON) for compact serialization suitable for bandwidth-constrained factory networks. Messages are routed through NATS bus with subject namespace `{stage}.{device_id}.{safe_tag}` for routing flexibility.

Generated code: `src/runpilot/proto_gen/runpilot/telemetry/v1/telemetry_pb2.py` (built from `proto/runpilot/telemetry/v1/telemetry.proto`). Pipeline bus: `src/runpilot/pipeline/bus.py`.

---

*Distilled from episodes: cc1307f84fa9d716, 3c48daa872145dc4*
