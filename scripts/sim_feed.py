"""Demo telemetry feed — publishes oscillating readings onto the NATS bus.

Simulates the device "sim-modbus" from config/runpilot.local.yaml without
any PLC or protocol server: readings enter at raw.> exactly where a driver
would publish them, so the full pipeline (validate → enrich → record →
workflows → alarms → SSE) runs for real.

motor_temp swings 60–100 °C (crosses the 85 °C demo threshold every ~2 min);
conveyor_speed jitters around 120 mm/s.

Run: uv run python scripts/sim_feed.py [nats://127.0.0.1:4222]
"""

from __future__ import annotations

import asyncio
import itertools
import math
import sys

from runpilot.drivers.base import Quality, TagReading
from runpilot.pipeline.bus import NATSBus

DEVICE = "sim-modbus"
_seq = itertools.count(1)


def _reading(tag_id: str, value: float, unit: str) -> TagReading:
    return TagReading.now(
        tag_id=tag_id,
        value=round(value, 2),
        raw_value=round(value, 2),
        quality=Quality.GOOD,
        unit=unit,
        data_type="float32",
        device_id=DEVICE,
        sequence=next(_seq),
    )


async def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else "nats://127.0.0.1:4222"
    bus = NATSBus(url)
    await bus.connect()
    print(f"feeding {DEVICE} telemetry to {url} (Ctrl-C to stop)")
    t = 0
    try:
        while True:
            temp = 80 + 20 * math.sin(t / 20)  # 60–100 °C
            speed = 120 + 8 * math.sin(t / 7)
            await bus.publish_reading("raw", _reading("motor_temp", temp, "celsius"))
            await bus.publish_reading("raw", _reading("conveyor_speed", speed, "mm/s"))
            t += 1
            await asyncio.sleep(1)
    finally:
        await bus.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
