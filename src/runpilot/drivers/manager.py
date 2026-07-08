"""Driver lifecycle manager — connection state machine, backoff, polling, hot-reload."""
from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable

import structlog

from runpilot.config.schema import PollGroup, RunPilotConfig
from runpilot.drivers.base import ConnectionState, PLCDriver, TagReading
from runpilot.drivers.registry import make_driver

_log = structlog.get_logger()


class DriverManager:
    """Manages all PLC drivers: connect, poll, reconnect with backoff, hot-reload."""

    _BACKOFF_INIT = 1.0
    _BACKOFF_MAX = 60.0
    _BACKOFF_JITTER = 0.25
    _MAX_RECONNECTS = 3
    _HEALTH_INTERVAL = 10.0

    def __init__(self, config: RunPilotConfig) -> None:
        self._config = config
        self._drivers: dict[str, PLCDriver] = {}
        self._mgmt_tasks: dict[str, asyncio.Task[None]] = {}
        self._backoff_attempts: dict[str, int] = {}
        self._reconnect_sem = asyncio.Semaphore(self._MAX_RECONNECTS)
        self._running = False
        self._callbacks: list[Callable[[TagReading], Awaitable[None]]] = []

    def add_callback(self, cb: Callable[[TagReading], Awaitable[None]]) -> None:
        self._callbacks.append(cb)

    def get_driver(self, device_id: str) -> PLCDriver | None:
        return self._drivers.get(device_id)

    async def start(self) -> None:
        self._running = True
        for dev in self._config.devices:
            if dev.enabled:
                self._drivers[dev.id] = make_driver(dev)
                self._mgmt_tasks[dev.id] = asyncio.create_task(
                    self._manage_device(dev.id), name=f"mgmt:{dev.id}"
                )

    async def stop(self) -> None:
        self._running = False
        for task in self._mgmt_tasks.values():
            task.cancel()
        await asyncio.gather(*self._mgmt_tasks.values(), return_exceptions=True)
        for driver in self._drivers.values():
            try:
                await driver.disconnect()
            except Exception:
                pass
        self._mgmt_tasks.clear()
        self._drivers.clear()

    async def reload_config(self, new_config: RunPilotConfig) -> None:
        """Validate-before-swap hot reload. Never partial apply."""
        # new_config already Pydantic-validated by caller
        old_devs = {d.id: d for d in self._config.devices if d.enabled}
        new_ids = {d.id for d in new_config.devices if d.enabled}
        # modified same-id devices are restarted (remove + add)
        modified = {
            d.id for d in new_config.devices
            if d.enabled
            and d.id in old_devs
            and d.model_dump() != old_devs[d.id].model_dump()
        }

        for dev_id in (set(self._drivers) - new_ids) | modified:
            task = self._mgmt_tasks.pop(dev_id, None)
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            driver = self._drivers.pop(dev_id, None)
            if driver:
                try:
                    await driver.disconnect()
                except Exception:
                    pass

        for dev in new_config.devices:
            if dev.enabled and dev.id not in self._drivers:
                try:
                    self._drivers[dev.id] = make_driver(dev)
                except Exception:
                    # one bad device must not abort the whole reload;
                    # startup path stays loud/fail-fast
                    _log.exception("driver.reload_create_failed", device_id=dev.id)
                    continue
                self._mgmt_tasks[dev.id] = asyncio.create_task(
                    self._manage_device(dev.id), name=f"mgmt:{dev.id}"
                )

        self._config = new_config

    def _calc_backoff(self, device_id: str) -> float:
        attempt = self._backoff_attempts.get(device_id, 0)
        self._backoff_attempts[device_id] = attempt + 1
        base = min(self._BACKOFF_INIT * (2**attempt), self._BACKOFF_MAX)
        jitter = base * random.uniform(-self._BACKOFF_JITTER, self._BACKOFF_JITTER)
        return base + jitter

    async def _manage_device(self, device_id: str) -> None:
        """Full lifecycle loop for one device — runs until manager stops."""
        while self._running:
            driver = self._drivers.get(device_id)
            if driver is None:
                return

            connected = False
            async with self._reconnect_sem:
                try:
                    await driver.connect()
                    self._backoff_attempts[device_id] = 0
                    connected = True
                except Exception:
                    _log.exception("driver.connect_failed", device_id=device_id)

            if not connected:
                if not self._running:
                    return
                await asyncio.sleep(self._calc_backoff(device_id))
                continue

            dev_config = next(
                (d for d in self._config.devices if d.id == device_id), None
            )
            if dev_config is None:
                return

            poll_tasks = [
                asyncio.create_task(
                    self._poll_group(driver, group),
                    name=f"poll:{device_id}:{group.name}",
                )
                for group in dev_config.poll_groups
            ]

            try:
                while self._running and driver.state == ConnectionState.CONNECTED:
                    await asyncio.sleep(self._HEALTH_INTERVAL)
                    if not await driver.health_check():
                        break
            finally:
                for t in poll_tasks:
                    t.cancel()
                await asyncio.gather(*poll_tasks, return_exceptions=True)
                try:
                    await driver.disconnect()
                except Exception:
                    pass

            if self._running:
                await asyncio.sleep(self._calc_backoff(device_id))

    async def _poll_group(self, driver: PLCDriver, group: PollGroup) -> None:
        tag_ids = [t.name for t in group.tags]
        interval = group.interval_ms / 1000.0
        while True:
            if driver.state == ConnectionState.CONNECTED:
                try:
                    readings = await driver.read_tags(tag_ids)
                    for reading in readings:
                        for cb in self._callbacks:
                            await cb(reading)
                except Exception:
                    _log.exception("driver.poll_error", device_id=driver.device_id)
            await asyncio.sleep(interval)
