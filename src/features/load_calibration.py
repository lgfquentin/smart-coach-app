from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


@dataclass
class MechanicalCalibrationResult:
    sport: str
    mechanical_factor: float
    confidence: float
    uncertainty: float
    lower_bound: float
    upper_bound: float
    sample_size: int
    conservative_mode: bool
    flags: List[str]


class MechanicalLoadCalibrator:
    """
    Calibrates athlete-specific mechanical stress factor from historical activities.

    Assumptions:
    - `tss` is the global stress proxy used by planner.
    - `trimp` is the best available metabolic proxy when HR is available.
    - Calibration must only use past activities (strict temporal causality).
    """

    SPORT_BOUNDS: Dict[str, Tuple[float, float]] = {
        "running": (0.90, 1.35),
        "trail_running": (0.95, 1.45),
        "cycling": (0.60, 0.95),
        "virtual_cycling": (0.60, 0.95),
        "football": (0.95, 1.30),
    }

    SPORT_DEFAULTS: Dict[str, float] = {
        "running": 1.05,
        "trail_running": 1.10,
        "cycling": 0.75,
        "virtual_cycling": 0.75,
        "football": 1.00,
    }

    def __init__(
        self,
        min_samples: int = 8,
        target_samples: int = 30,
        confidence_threshold: float = 0.55,
    ):
        self.min_samples = max(3, int(min_samples))
        self.target_samples = max(self.min_samples, int(target_samples))
        self.confidence_threshold = float(confidence_threshold)

    def _fallback(self, sport: str, reason_flag: str) -> MechanicalCalibrationResult:
        sport_key = sport if sport in self.SPORT_DEFAULTS else "running"
        lower, upper = self.SPORT_BOUNDS.get(sport_key, (0.85, 1.35))
        factor = self.SPORT_DEFAULTS.get(sport_key, 1.0)
        return MechanicalCalibrationResult(
            sport=sport_key,
            mechanical_factor=float(factor),
            confidence=0.0,
            uncertainty=0.30,
            lower_bound=float(lower),
            upper_bound=float(upper),
            sample_size=0,
            conservative_mode=True,
            flags=[reason_flag, "conservative_mode"],
        )

    def calibrate(
        self,
        activities: pd.DataFrame,
        sport: str = "running",
        as_of_date: Optional[date] = None,
    ) -> MechanicalCalibrationResult:
        if activities is None or activities.empty:
            return self._fallback(sport, "no_activity_history")

        sport_key = sport if sport in self.SPORT_DEFAULTS else "running"
        lower, upper = self.SPORT_BOUNDS.get(sport_key, (0.85, 1.35))
        default_factor = self.SPORT_DEFAULTS.get(sport_key, 1.0)

        df = activities.copy()
        if "start_time" not in df.columns:
            return self._fallback(sport_key, "missing_start_time")

        df["start_time"] = pd.to_datetime(df["start_time"], errors="coerce")
        df = df.dropna(subset=["start_time"])
        if df.empty:
            return self._fallback(sport_key, "invalid_timestamps")

        # Strict anti-leakage: only use activities strictly before as_of_date.
        if as_of_date is not None:
            cutoff = pd.Timestamp(as_of_date)
            df = df[df["start_time"] < cutoff]

        if df.empty:
            return self._fallback(sport_key, "no_past_samples")

        if "sport" in df.columns:
            if sport_key == "running":
                df = df[df["sport"].isin(["running", "trail_running"])]
            elif sport_key == "cycling":
                df = df[df["sport"].isin(["cycling", "virtual_cycling"])]
            else:
                df = df[df["sport"] == sport_key]

        required_cols = {"tss", "trimp"}
        if not required_cols.issubset(df.columns):
            return self._fallback(sport_key, "missing_tss_or_trimp")

        df["tss"] = pd.to_numeric(df["tss"], errors="coerce")
        df["trimp"] = pd.to_numeric(df["trimp"], errors="coerce")
        df = df.dropna(subset=["tss", "trimp"])
        df = df[(df["tss"] > 0) & (df["trimp"] > 0)]

        if df.empty:
            return self._fallback(sport_key, "no_valid_tss_trimp_pairs")

        ratio = (df["tss"] / df["trimp"]).replace([np.inf, -np.inf], np.nan).dropna()
        ratio = ratio[ratio > 0]
        if ratio.empty:
            return self._fallback(sport_key, "invalid_ratio_values")

        # Robust filtering to reduce outlier influence.
        q_low = float(ratio.quantile(0.10))
        q_high = float(ratio.quantile(0.90))
        clipped = ratio.clip(lower=q_low, upper=q_high)

        raw_factor = float(np.median(clipped.values))
        mad = float(np.median(np.abs(clipped.values - raw_factor)))
        robust_sigma = max(1e-6, 1.4826 * mad)

        bounded_factor = float(np.clip(raw_factor, lower, upper))
        n = int(len(clipped))

        confidence_n = min(1.0, n / float(self.target_samples))
        confidence_dispersion = float(np.exp(-robust_sigma / 0.35))
        confidence = max(0.0, min(1.0, confidence_n * confidence_dispersion))

        conservative_mode = (n < self.min_samples) or (confidence < self.confidence_threshold)
        flags: List[str] = []
        if n < self.min_samples:
            flags.append("insufficient_samples")
        if confidence < self.confidence_threshold:
            flags.append("low_confidence")
        if raw_factor < lower or raw_factor > upper:
            flags.append("factor_clipped_to_bounds")

        # Conservative shrinkage toward prior when evidence is weak.
        if conservative_mode:
            shrink = max(0.10, confidence)
            bounded_factor = float(default_factor + shrink * (bounded_factor - default_factor))
            robust_sigma = max(robust_sigma, 0.20)
            flags.append("conservative_mode")

        lower_ci = float(np.clip(bounded_factor - 1.28 * robust_sigma, lower, upper))
        upper_ci = float(np.clip(bounded_factor + 1.28 * robust_sigma, lower, upper))

        return MechanicalCalibrationResult(
            sport=sport_key,
            mechanical_factor=round(bounded_factor, 4),
            confidence=round(confidence, 4),
            uncertainty=round(robust_sigma, 4),
            lower_bound=round(lower_ci, 4),
            upper_bound=round(upper_ci, 4),
            sample_size=n,
            conservative_mode=conservative_mode,
            flags=flags,
        )
