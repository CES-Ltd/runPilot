"""Statistical anomaly detection — Z-score, IQR, rate-of-change."""

from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass, field

from runpilot.config.schema import AnomalyConfig


@dataclass
class AnomalyResult:
    tag_id: str
    value: float
    detector: str
    score: float
    is_anomaly: bool
    timestamp: float


@dataclass
class _TagStats:
    values: deque = field(default_factory=lambda: deque(maxlen=1000))
    last_value: float | None = None
    last_ts: float | None = None


class AnomalyDetector:
    def __init__(self, config: AnomalyConfig) -> None:
        self.config = config
        self._stats: dict[str, _TagStats] = defaultdict(_TagStats)

    def detect(
        self, tag_id: str, value: float, timestamp: float
    ) -> list[AnomalyResult]:
        stats = self._stats[tag_id]
        results: list[AnomalyResult] = []

        if len(stats.values) >= 3:
            results.extend(self._zscore(tag_id, value, timestamp, stats))
            results.extend(self._iqr(tag_id, value, timestamp, stats))

        if self.config.rate_of_change_threshold is not None:
            results.extend(
                self._rate_of_change(tag_id, value, timestamp, stats)
            )

        stats.values.append(value)
        stats.last_value = value
        stats.last_ts = timestamp
        return results

    def _zscore(
        self,
        tag_id: str,
        value: float,
        timestamp: float,
        stats: _TagStats,
    ) -> list[AnomalyResult]:
        vals = list(stats.values)
        mean = sum(vals) / len(vals)
        variance = sum((v - mean) ** 2 for v in vals) / len(vals)
        std = math.sqrt(variance) if variance > 0 else 0.0
        if std == 0:
            return []
        z = abs(value - mean) / std
        return [
            AnomalyResult(
                tag_id=tag_id,
                value=value,
                detector="zscore",
                score=z,
                is_anomaly=z > self.config.zscore_threshold,
                timestamp=timestamp,
            )
        ]

    def _iqr(
        self,
        tag_id: str,
        value: float,
        timestamp: float,
        stats: _TagStats,
    ) -> list[AnomalyResult]:
        vals = sorted(stats.values)
        n = len(vals)
        q1 = vals[n // 4]
        q3 = vals[3 * n // 4]
        iqr = q3 - q1
        if iqr == 0:
            return []
        lo = q1 - self.config.iqr_multiplier * iqr
        hi = q3 + self.config.iqr_multiplier * iqr
        outside = value < lo or value > hi
        score = 0.0
        if iqr > 0:
            score = max(abs(value - q1), abs(value - q3)) / iqr
        return [
            AnomalyResult(
                tag_id=tag_id,
                value=value,
                detector="iqr",
                score=score,
                is_anomaly=outside,
                timestamp=timestamp,
            )
        ]

    def _rate_of_change(
        self,
        tag_id: str,
        value: float,
        timestamp: float,
        stats: _TagStats,
    ) -> list[AnomalyResult]:
        if stats.last_value is None or stats.last_ts is None:
            return []
        dt = timestamp - stats.last_ts
        if dt <= 0:
            return []
        roc = abs(value - stats.last_value) / dt
        threshold = self.config.rate_of_change_threshold
        assert threshold is not None
        return [
            AnomalyResult(
                tag_id=tag_id,
                value=value,
                detector="rate_of_change",
                score=roc,
                is_anomaly=roc > threshold,
                timestamp=timestamp,
            )
        ]
