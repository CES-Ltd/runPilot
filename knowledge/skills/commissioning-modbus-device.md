---
name: commissioning-modbus-device
description: Steps to add and verify a new Modbus TCP/RTU device in RunPilot
---

## When to use
A technician is wiring up a new Modbus device and readings are missing or
look wrong.

## Config essentials (config/runpilot.yaml → devices)
- `driver: modbus_tcp` with `host`/`port` (default 502), or
  `driver: modbus_rtu` with `host: /dev/ttyUSB0` and
  `extra: {baudrate: 9600, parity: N, stopbits: 1}`.
- `extra.unit_id`: the slave id (default 1). Wrong unit id = timeouts or
  exception responses.
- Addresses: `40001`+ holding registers, `30001`+ input registers,
  `10001`+ discrete inputs, `1`–`9999` coils.
- `data_type`: bool, uint16, int16, int32, uint32, float32. 32-bit types
  occupy two registers.
- `byte_order`: if a float32 reads as garbage or a huge number, try
  `big_word_swap` (most common fix), then `little`, then `little_word_swap`.
- `scale_factor` / `scale_offset`: value = raw × factor + offset.

## Verification
1. Check the device state via `get_workflow_status`/palette or ask the user
   for the dashboard device state (connected/backoff).
2. Call `query_timeseries` on one tag for the last 10 minutes — data flowing?
3. Quality `bad` on all tags = connection/unit-id problem. Quality `good`
   but wrong magnitude = byte_order or scale_factor.
4. A value stuck constant: check the register address against the device's
   register map — off-by-one between 0-based and 1-based docs is the most
   common commissioning error (RunPilot addresses are 1-based, 4xxxx style).
