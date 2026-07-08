"""Hardware capability profiles."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class HardwareProfile:
    name: str
    ram_mb: int
    max_local_llm: bool
    docker_supported: bool
    max_poll_rate_hz: int
    max_tags: int


PROFILES: dict[str, HardwareProfile] = {
    "rpi4_4gb": HardwareProfile(
        name="rpi4_4gb", ram_mb=4096, max_local_llm=False,
        docker_supported=True, max_poll_rate_hz=100, max_tags=500,
    ),
    "rpi5_8gb": HardwareProfile(
        name="rpi5_8gb", ram_mb=8192, max_local_llm=True,
        docker_supported=True, max_poll_rate_hz=500, max_tags=2000,
    ),
    "generic_x86": HardwareProfile(
        name="generic_x86", ram_mb=16384, max_local_llm=True,
        docker_supported=True, max_poll_rate_hz=1000, max_tags=5000,
    ),
}


def detect() -> HardwareProfile:
    try:
        with open("/proc/cpuinfo") as f:
            cpuinfo = f.read().lower()
        if "raspberry pi 5" in cpuinfo or "bcm2712" in cpuinfo:
            return PROFILES["rpi5_8gb"]
        if "raspberry pi" in cpuinfo or "bcm2711" in cpuinfo:
            return PROFILES["rpi4_4gb"]
    except FileNotFoundError:
        pass
    return PROFILES["generic_x86"]


def recommend_config(profile: HardwareProfile) -> dict:
    cfg: dict = {
        "max_poll_rate_hz": profile.max_poll_rate_hz,
        "max_tags": profile.max_tags,
    }
    if not profile.max_local_llm:
        cfg["ai"] = {
            "llm": {"provider": "litellm", "fallback_to_cloud": True},
            "agent": {"cloud_first": True},  # 4GB: cloud → rule-based only
            "idle_unload_s": 0,
        }
    else:
        cfg["ai"] = {
            "llm": {"provider": "ollama", "model": "phi3:mini"},
            "idle_unload_s": 300,
        }
    if profile.ram_mb <= 4096:
        cfg["pipeline"] = {"aggregate_windows": ["1m", "1h"]}
        cfg["buffer_size"] = 5000
    else:
        cfg["pipeline"] = {"aggregate_windows": ["10s", "1m", "5m", "1h"]}
        cfg["buffer_size"] = 20000
    return cfg
