from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np


@dataclass
class ReadinessAssessment:
    score: float
    level: str
    flags: List[str]
    z_scores: Dict[str, float]
    data_quality_score: float
    signal_quality: Dict[str, float]
    negative_signals_count: int
    negative_signals: List[str]
    hysteresis_streak_days: int
    cooldown_active: bool
    hard_override_allowed: bool


class ReadinessEngine:
    """
    Computes individualized readiness with:
    - robust signal quality scoring (0-1)
    - quality-weighted readiness contribution
    - 2/4 negative signal rule + hysteresis before red
    - cooldown-based hard override guard
    """

    SIGNAL_SPECS = {
        "hrv_rmssd": {"invert": False, "min": 5, "max": 250, "weight": 0.35, "neg_threshold": -1.0},
        "sleep_hours": {"invert": False, "min": 2, "max": 14, "weight": 0.25, "neg_threshold": -1.0},
        "srpe_fatigue": {"invert": True, "min": 0, "max": 10, "weight": 0.25, "neg_threshold": -0.8},
        "pain_score": {"invert": True, "min": 0, "max": 10, "weight": 0.15, "neg_threshold": -0.8},
    }

    LEGACY_FLAG_MAP = {
        "hrv_rmssd": "hrv_suppressed",
        "sleep_hours": "sleep_debt",
        "srpe_fatigue": "high_fatigue",
        "pain_score": "pain_alert",
    }

    CORE_SIGNALS = ("hrv_rmssd", "sleep_hours", "srpe_fatigue")

    def __init__(self, baseline_window: int = 14):
        self.baseline_window = max(7, int(baseline_window))

    def _is_valid_value(self, value: Optional[float], low: float, high: float) -> bool:
        if value is None:
            return False
        try:
            v = float(value)
        except (TypeError, ValueError):
            return False
        return np.isfinite(v) and low <= v <= high

    def _sanitize_history(self, history: Optional[List[float]], low: float, high: float) -> List[float]:
        if not history:
            return []
        cleaned: List[float] = []
        for value in history:
            if self._is_valid_value(value, low, high):
                cleaned.append(float(value))
        return cleaned

    def _signal_quality(
        self,
        current: Optional[float],
        history: List[float],
        low: float,
        high: float,
    ) -> Tuple[float, bool]:
        current_valid = 1.0 if self._is_valid_value(current, low, high) else 0.0
        history_coverage = min(1.0, len(history) / float(self.baseline_window))
        usable_history = len(history) >= 5

        if usable_history:
            recent = np.array(history[-self.baseline_window:], dtype=float)
            hist_std = float(np.std(recent))
            variability_score = 1.0 if hist_std > 1e-6 else 0.5
        else:
            variability_score = 0.0

        quality = (0.5 * current_valid) + (0.35 * history_coverage) + (0.15 * variability_score)
        quality = float(max(0.0, min(1.0, quality)))
        usable = bool(current_valid and usable_history)
        return quality, usable

    def _z_from_history(self, current: Optional[float], history: List[float], invert: bool = False) -> float:
        """Computes z-score using historical values only (no current in baseline)."""
        if current is None or not history or len(history) < 5:
            return 0.0

        recent = np.array(history[-self.baseline_window:], dtype=float)
        median = float(np.median(recent))
        mad = float(np.median(np.abs(recent - median)))
        robust_std = 1.4826 * mad
        if robust_std < 1e-6:
            robust_std = float(np.std(recent))
        if robust_std < 1e-6:
            return 0.0

        z = (float(current) - median) / robust_std
        z = float(np.clip(z, -5.0, 5.0))
        return float(-z if invert else z)

    def _negative_streak(self, recent_negative_counts: Optional[List[int]], threshold: int = 2) -> int:
        if not recent_negative_counts:
            return 0
        streak = 0
        for value in reversed(recent_negative_counts):
            try:
                count = int(value)
            except (TypeError, ValueError):
                break
            if count >= threshold:
                streak += 1
            else:
                break
        return streak

    def assess(
        self,
        hrv_rmssd: Optional[float] = None,
        sleep_hours: Optional[float] = None,
        srpe_fatigue: Optional[float] = None,
        pain_score: Optional[float] = None,
        hrv_history: Optional[List[float]] = None,
        sleep_history: Optional[List[float]] = None,
        srpe_history: Optional[List[float]] = None,
        pain_history: Optional[List[float]] = None,
        recent_negative_counts: Optional[List[int]] = None,
        hours_since_last_hard_override: Optional[float] = None,
        quality_floor_for_hard_override: float = 0.55,
        red_hysteresis_days: int = 2,
    ) -> ReadinessAssessment:
        """
        Returns readiness score in [0, 100] with traffic-light level.

        Red level is gated by:
        - at least 2 negative signals out of 4
        - hysteresis streak (default 2 consecutive days)
        """
        signal_values = {
            "hrv_rmssd": hrv_rmssd,
            "sleep_hours": sleep_hours,
            "srpe_fatigue": srpe_fatigue,
            "pain_score": pain_score,
        }
        signal_histories_raw = {
            "hrv_rmssd": hrv_history,
            "sleep_hours": sleep_history,
            "srpe_fatigue": srpe_history,
            "pain_score": pain_history,
        }

        core_signals_missing = all(
            not self._is_valid_value(
                signal_values[signal_name],
                self.SIGNAL_SPECS[signal_name]["min"],
                self.SIGNAL_SPECS[signal_name]["max"],
            )
            for signal_name in self.CORE_SIGNALS
        )

        z_scores: Dict[str, float] = {}
        signal_quality: Dict[str, float] = {}
        usable_signal: Dict[str, bool] = {}

        component_score = 0.0
        for signal_name, spec in self.SIGNAL_SPECS.items():
            current_val = signal_values[signal_name]
            history = self._sanitize_history(
                signal_histories_raw[signal_name],
                low=spec["min"],
                high=spec["max"],
            )
            quality, usable = self._signal_quality(
                current=current_val,
                history=history,
                low=spec["min"],
                high=spec["max"],
            )
            z = self._z_from_history(current_val, history, invert=spec["invert"])

            signal_quality[signal_name] = round(quality, 4)
            usable_signal[signal_name] = usable
            z_scores[signal_name] = round(z, 3)
            component_score += float(spec["weight"]) * z

        data_quality_score = float(np.mean(list(signal_quality.values()))) if signal_quality else 0.0
        data_quality_score = float(np.clip(data_quality_score, 0.0, 1.0))

        if core_signals_missing:
            return ReadinessAssessment(
                score=50.0,
                level="green",
                flags=["readiness_neutral_fallback_missing_core_signals"],
                z_scores=z_scores,
                data_quality_score=round(min(data_quality_score, 0.5), 4),
                signal_quality=signal_quality,
                negative_signals_count=0,
                negative_signals=[],
                hysteresis_streak_days=0,
                cooldown_active=False,
                hard_override_allowed=False,
            )

        # Quality-weighted contribution: low-quality readiness stays closer to neutral (50).
        quality_weight = 0.25 + (0.75 * data_quality_score)
        raw = 50.0 + (component_score * 12.0 * quality_weight)
        score = float(np.clip(raw, 0.0, 100.0))

        negative_signals = []
        for signal_name, spec in self.SIGNAL_SPECS.items():
            if usable_signal[signal_name] and z_scores[signal_name] <= spec["neg_threshold"]:
                negative_signals.append(signal_name)
        negative_signals_count = len(negative_signals)

        previous_streak = self._negative_streak(recent_negative_counts, threshold=2)
        hysteresis_streak_days = previous_streak + 1 if negative_signals_count >= 2 else 0
        red_hysteresis_days = max(1, int(red_hysteresis_days))
        red_by_hysteresis = hysteresis_streak_days >= red_hysteresis_days

        if red_by_hysteresis:
            level = "red"
        elif score < 60 or negative_signals_count >= 1:
            level = "orange"
        else:
            level = "green"

        cooldown_active = (
            hours_since_last_hard_override is not None
            and float(hours_since_last_hard_override) < 48.0
        )
        low_quality = data_quality_score < float(quality_floor_for_hard_override)
        hard_override_allowed = bool(level == "red" and not low_quality and not cooldown_active)

        flags: List[str] = []
        for signal_name in negative_signals:
            flags.append(self.LEGACY_FLAG_MAP[signal_name])
        if negative_signals_count >= 2 and not red_by_hysteresis:
            flags.append("red_hysteresis_pending")
        if low_quality:
            flags.append("readiness_low_quality")
        if cooldown_active:
            flags.append("readiness_cooldown_active")
        if level == "red" and not hard_override_allowed:
            flags.append("hard_override_blocked")

        return ReadinessAssessment(
            score=round(score, 1),
            level=level,
            flags=flags,
            z_scores=z_scores,
            data_quality_score=round(data_quality_score, 4),
            signal_quality=signal_quality,
            negative_signals_count=negative_signals_count,
            negative_signals=negative_signals,
            hysteresis_streak_days=hysteresis_streak_days,
            cooldown_active=bool(cooldown_active),
            hard_override_allowed=hard_override_allowed,
        )
