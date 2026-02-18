from dataclasses import dataclass
from datetime import datetime
from typing import Dict
from zoneinfo import ZoneInfo


@dataclass
class TriggerSignals:
    match_j_minus_1: bool = False
    knee_red: bool = False
    critical_load_delta: bool = False
    standard_load_delta: bool = False


@dataclass
class TriggerDecision:
    winner: str
    reason: str
    priority_score: int


def resolve_trigger_priority(signals: TriggerSignals) -> TriggerDecision:
    """
    Strict priority resolver used everywhere in planning.
    Order: match J-1 > knee red > critical load > standard load > none.
    """
    if signals.match_j_minus_1:
        return TriggerDecision(
            winner="match_j_minus_1",
            reason="Match is tomorrow; freshness takes absolute priority.",
            priority_score=400,
        )
    if signals.knee_red:
        return TriggerDecision(
            winner="knee_red",
            reason="Knee safety threshold reached; running is disallowed.",
            priority_score=300,
        )
    if signals.critical_load_delta:
        return TriggerDecision(
            winner="critical_load_delta",
            reason="Critical realized-vs-planned load delta detected.",
            priority_score=200,
        )
    if signals.standard_load_delta:
        return TriggerDecision(
            winner="standard_load_delta",
            reason="Standard realized-vs-planned load delta detected.",
            priority_score=100,
        )
    return TriggerDecision(
        winner="none",
        reason="No trigger exceeded thresholds.",
        priority_score=0,
    )


def amber_reduction_pct(readiness_score: float) -> float:
    """
    Fixed amber rule: if readiness < 70, reduction = 100 - readiness.
    """
    score = max(0.0, min(100.0, float(readiness_score)))
    if score >= 70.0:
        return 0.0
    return 100.0 - score


def business_now(athlete_timezone: str) -> datetime:
    return datetime.now(ZoneInfo(athlete_timezone))


def business_day_iso(athlete_timezone: str) -> str:
    return business_now(athlete_timezone).date().isoformat()


def is_relative_delta(realized: float, planned: float, threshold: float) -> bool:
    if planned <= 0:
        return False
    return abs(float(realized) - float(planned)) / float(planned) > float(threshold)


def build_cooldown_state_payload(state: Dict) -> Dict:
    def _iso_or_none(value):
        return value.isoformat() if hasattr(value, "isoformat") else None

    lock_until = state.get("lock_until")
    window_start = state.get("window_start")
    last_hard_override_at = state.get("last_hard_override_at")
    return {
        "replans_24h": int(state.get("replans_24h", 0) or 0),
        "lock_until": _iso_or_none(lock_until),
        "window_start": _iso_or_none(window_start),
        "last_hard_override_at": _iso_or_none(last_hard_override_at),
    }
