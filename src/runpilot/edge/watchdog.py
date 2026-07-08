"""System health watchdog."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Alert:
    level: str
    message: str
    metric: str
    value: float
    threshold: float


class Watchdog:
    def __init__(
        self,
        disk_warn: float = 80.0,
        disk_crit: float = 90.0,
        mem_warn: float = 80.0,
        mem_crit: float = 90.0,
        temp_warn: float = 70.0,
        temp_crit: float = 80.0,
    ) -> None:
        self.disk_warn = disk_warn
        self.disk_crit = disk_crit
        self.mem_warn = mem_warn
        self.mem_crit = mem_crit
        self.temp_warn = temp_warn
        self.temp_crit = temp_crit

    def check_disk(self, path: str = "/") -> dict:
        usage = shutil.disk_usage(path)
        pct = usage.used / usage.total * 100
        return {
            "total_gb": round(usage.total / (1024**3), 2),
            "used_gb": round(usage.used / (1024**3), 2),
            "free_gb": round(usage.free / (1024**3), 2),
            "used_pct": round(pct, 1),
        }

    def check_memory(self) -> dict | None:
        try:
            meminfo = Path("/proc/meminfo").read_text()
            info: dict[str, int] = {}
            for line in meminfo.splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    info[parts[0].rstrip(":")] = int(parts[1])
            total = info.get("MemTotal", 0)
            avail = info.get("MemAvailable", 0)
            if total == 0:
                return None
            used = total - avail
            return {
                "total_mb": total // 1024,
                "used_mb": used // 1024,
                "available_mb": avail // 1024,
                "used_pct": round(used / total * 100, 1),
            }
        except (FileNotFoundError, PermissionError):
            return None

    def check_cpu_temp(self) -> float | None:
        try:
            thermal = Path("/sys/class/thermal/thermal_zone0/temp")
            return int(thermal.read_text().strip()) / 1000.0
        except (FileNotFoundError, PermissionError, ValueError):
            return None

    def _alert(
        self, level: str, msg: str, metric: str, val: float, thr: float
    ) -> Alert:
        return Alert(level, msg, metric, val, thr)

    def evaluate(self, disk_path: str = "/") -> list[Alert]:
        alerts: list[Alert] = []
        disk = self.check_disk(disk_path)
        pct = disk["used_pct"]
        if pct >= self.disk_crit:
            alerts.append(self._alert(
                "critical", f"Disk {pct}% full",
                "disk_pct", pct, self.disk_crit,
            ))
        elif pct >= self.disk_warn:
            alerts.append(self._alert(
                "warning", f"Disk {pct}% full",
                "disk_pct", pct, self.disk_warn,
            ))

        mem = self.check_memory()
        if mem:
            mp = mem["used_pct"]
            if mp >= self.mem_crit:
                alerts.append(self._alert(
                    "critical", f"Memory {mp}% used",
                    "mem_pct", mp, self.mem_crit,
                ))
            elif mp >= self.mem_warn:
                alerts.append(self._alert(
                    "warning", f"Memory {mp}% used",
                    "mem_pct", mp, self.mem_warn,
                ))

        temp = self.check_cpu_temp()
        if temp is not None:
            if temp >= self.temp_crit:
                alerts.append(self._alert(
                    "critical", f"CPU {temp}C",
                    "cpu_temp", temp, self.temp_crit,
                ))
            elif temp >= self.temp_warn:
                alerts.append(self._alert(
                    "warning", f"CPU {temp}C",
                    "cpu_temp", temp, self.temp_warn,
                ))

        return alerts
