"""Predictive-maintenance health tracker — per-asset 0–100 health score.

health = 100 − 60·anomaly_rate − 40·vibration_trend. Anomaly rate comes
from Isolation Forest over the asset's numeric bound tags when sklearn is
installed and ai.anomaly.isolation_forest_enabled is true; otherwise from
the existing statistical detector (z-score/IQR) — the score always
computes, the ML path just sharpens it.
"""

from __future__ import annotations

from collections import deque
from typing import Any

import structlog

from runpilot.ai.anomaly.detector import AnomalyDetector

_log = structlog.get_logger()

_WINDOW = 240            # samples of anomaly outcomes per asset
_TREND_WINDOW = 120      # vibration samples for slope estimate
_REFIT_EVERY = 50        # IF refits, in observations
_MIN_FIT = 100


class _AssetHealth:
    def __init__(self) -> None:
        self.outcomes: deque[bool] = deque(maxlen=_WINDOW)
        self.features: deque[list[float]] = deque(maxlen=1000)
        self.feature_names: list[str] = []
        self.last_values: dict[str, float] = {}
        self.vibration: deque[float] = deque(maxlen=_TREND_WINDOW)
        self.vib_baseline: float | None = None
        self.since_fit = 0
        self.model: Any = None


class HealthTracker:
    def __init__(self, config: Any) -> None:
        self._cfg = config
        self._assets: dict[str, _AssetHealth] = {}
        self._detector = AnomalyDetector(config.ai.anomaly)
        self._if_warned = False

    def observe(self, asset_id: str, tag: str, value: float, ts: float) -> None:
        h = self._assets.setdefault(asset_id, _AssetHealth())
        h.last_values[tag] = value
        if "vib" in tag:
            h.vibration.append(value)
            if h.vib_baseline is None and len(h.vibration) >= 30:
                h.vib_baseline = sum(h.vibration) / len(h.vibration)

        anomalous = self._detect(asset_id, h, tag, value, ts)
        h.outcomes.append(anomalous)

    def _detect(self, asset_id: str, h: _AssetHealth, tag: str,
                value: float, ts: float) -> bool:
        if self._cfg.ai.anomaly.isolation_forest_enabled:
            result = self._detect_if(h)
            if result is not None:
                return result
        results = self._detector.detect(f"{asset_id}.{tag}", value, ts)
        return any(r.is_anomaly for r in results)

    def _detect_if(self, h: _AssetHealth) -> bool | None:
        """Isolation Forest over the asset's latest feature vector; None
        means 'not ready / unavailable' → caller falls back to stats."""
        try:
            from sklearn.ensemble import IsolationForest
        except ImportError:
            if not self._if_warned:
                _log.warning("pdm.sklearn_missing", fallback="stats")
                self._if_warned = True
            return None
        names = sorted(h.last_values)
        if h.feature_names != names:
            h.feature_names = names
            h.features.clear()
            h.model = None
        vec = [h.last_values[n] for n in names]
        h.features.append(vec)
        h.since_fit += 1
        if len(h.features) < _MIN_FIT:
            return None
        if h.model is None or h.since_fit >= _REFIT_EVERY:
            h.model = IsolationForest(
                contamination=0.02, n_estimators=50, random_state=0
            ).fit(list(h.features))
            h.since_fit = 0
        return bool(h.model.predict([vec])[0] == -1)

    def scores(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for asset_id, h in self._assets.items():
            if not h.outcomes:
                continue
            anomaly_rate = sum(h.outcomes) / len(h.outcomes)
            trend = 0.0
            if h.vib_baseline and h.vibration:
                recent = sum(list(h.vibration)[-20:]) / min(len(h.vibration), 20)
                # normalized growth over baseline, capped at 1
                trend = max(0.0, min(1.0, (recent - h.vib_baseline)
                                     / (h.vib_baseline * 3)))
            out[asset_id] = max(
                0.0, min(100.0, 100.0 - 60.0 * anomaly_rate - 40.0 * trend)
            )
        return out
