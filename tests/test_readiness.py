import pytest

from src.features.readiness import ReadinessEngine


@pytest.fixture
def engine():
    return ReadinessEngine(baseline_window=14)


class TestReadinessEngine:
    def test_green_when_signals_are_above_baseline(self, engine):
        assessment = engine.assess(
            hrv_rmssd=55,
            sleep_hours=8.0,
            srpe_fatigue=3.0,
            pain_score=2.0,
            hrv_history=[45, 46, 47, 48, 49, 50, 48, 47, 49, 50],
            sleep_history=[7.0, 7.1, 7.2, 7.0, 7.3, 7.1, 7.0, 7.2, 7.1, 7.0],
            srpe_history=[4.5, 4.0, 4.3, 4.2, 4.1, 4.4, 4.0, 4.2, 4.1, 4.3],
            pain_history=[3.0, 3.5, 3.2, 3.1, 3.0, 3.2, 3.1, 3.2, 3.0, 3.1],
        )
        assert assessment.level == "green"
        assert assessment.score >= 60
        assert 0.0 <= assessment.data_quality_score <= 1.0
        assert assessment.hard_override_allowed is False

    def test_red_requires_hysteresis_two_days(self, engine):
        assessment = engine.assess(
            hrv_rmssd=20,
            sleep_hours=4.5,
            srpe_fatigue=9.0,
            pain_score=8.0,
            hrv_history=[45, 46, 44, 47, 48, 46, 45, 47, 46, 45],
            sleep_history=[7.2, 7.1, 7.0, 7.3, 7.1, 7.2, 7.0, 7.1, 7.2, 7.0],
            srpe_history=[4.0, 4.2, 4.1, 4.0, 4.3, 4.1, 4.2, 4.0, 4.1, 4.2],
            pain_history=[2.0, 2.2, 2.1, 2.0, 2.1, 2.2, 2.0, 2.1, 2.2, 2.0],
            recent_negative_counts=[3],
        )
        assert assessment.level == "red"
        assert assessment.negative_signals_count >= 2
        assert "hrv_suppressed" in assessment.flags
        assert assessment.hard_override_allowed is True

    def test_hysteresis_pending_on_first_negative_day(self, engine):
        assessment = engine.assess(
            hrv_rmssd=22,
            sleep_hours=5.0,
            srpe_fatigue=8.5,
            pain_score=7.0,
            hrv_history=[45, 46, 44, 47, 48, 46, 45, 47, 46, 45],
            sleep_history=[7.2, 7.1, 7.0, 7.3, 7.1, 7.2, 7.0, 7.1, 7.2, 7.0],
            srpe_history=[4.0, 4.2, 4.1, 4.0, 4.3, 4.1, 4.2, 4.0, 4.1, 4.2],
            pain_history=[2.0, 2.2, 2.1, 2.0, 2.1, 2.2, 2.0, 2.1, 2.2, 2.0],
            recent_negative_counts=[1],
        )
        assert assessment.level == "orange"
        assert "red_hysteresis_pending" in assessment.flags
        assert assessment.hard_override_allowed is False

    def test_low_quality_blocks_hard_override(self, engine):
        assessment = engine.assess(
            hrv_rmssd=20,
            sleep_hours=4.5,
            srpe_fatigue=None,
            pain_score=None,
            hrv_history=[45, 46, 44, 47, 48, 46, 45, 47, 46, 45],
            sleep_history=[7.2, 7.1, 7.0, 7.3, 7.1, 7.2, 7.0, 7.1, 7.2, 7.0],
            srpe_history=None,
            pain_history=None,
            recent_negative_counts=[2],
        )
        assert assessment.level == "red"
        assert assessment.data_quality_score < 0.55
        assert assessment.hard_override_allowed is False
        assert "readiness_low_quality" in assessment.flags

    def test_cooldown_blocks_hard_override(self, engine):
        assessment = engine.assess(
            hrv_rmssd=20,
            sleep_hours=4.5,
            srpe_fatigue=9.0,
            pain_score=8.0,
            hrv_history=[45, 46, 44, 47, 48, 46, 45, 47, 46, 45],
            sleep_history=[7.2, 7.1, 7.0, 7.3, 7.1, 7.2, 7.0, 7.1, 7.2, 7.0],
            srpe_history=[4.0, 4.2, 4.1, 4.0, 4.3, 4.1, 4.2, 4.0, 4.1, 4.2],
            pain_history=[2.0, 2.2, 2.1, 2.0, 2.1, 2.2, 2.0, 2.1, 2.2, 2.0],
            recent_negative_counts=[3],
            hours_since_last_hard_override=24,
        )
        assert assessment.level == "red"
        assert assessment.cooldown_active is True
        assert assessment.hard_override_allowed is False
        assert "readiness_cooldown_active" in assessment.flags

    def test_missing_history_is_neutral_not_crash(self, engine):
        assessment = engine.assess(hrv_rmssd=50, sleep_hours=7.5)
        assert 0 <= assessment.score <= 100
        assert assessment.level in {"green", "orange", "red"}

    def test_quality_weighting_shrinks_score_toward_neutral(self, engine):
        high_quality = engine.assess(
            hrv_rmssd=30,
            sleep_hours=5.5,
            srpe_fatigue=8.0,
            pain_score=7.0,
            hrv_history=[45, 46, 44, 47, 48, 46, 45, 47, 46, 45, 46, 47, 45, 46],
            sleep_history=[7.2, 7.1, 7.0, 7.3, 7.1, 7.2, 7.0, 7.1, 7.2, 7.0, 7.1, 7.2, 7.1, 7.0],
            srpe_history=[4.0, 4.2, 4.1, 4.0, 4.3, 4.1, 4.2, 4.0, 4.1, 4.2, 4.1, 4.2, 4.1, 4.2],
            pain_history=[2.0, 2.2, 2.1, 2.0, 2.1, 2.2, 2.0, 2.1, 2.2, 2.0, 2.1, 2.0, 2.1, 2.2],
            recent_negative_counts=[2],
        )

        low_quality = engine.assess(
            hrv_rmssd=30,
            sleep_hours=5.5,
            srpe_fatigue=8.0,
            pain_score=7.0,
            hrv_history=[47, 46, 45, 46, 45],
            sleep_history=[7.2, 7.1, 7.2, 7.1, 7.0],
            srpe_history=[4.2, 4.1, 4.2, 4.1, 4.0],
            pain_history=[2.2, 2.1, 2.0, 2.1, 2.2],
            recent_negative_counts=[2],
        )

        assert low_quality.data_quality_score < high_quality.data_quality_score
        assert abs(low_quality.score - 50.0) <= abs(high_quality.score - 50.0)

    def test_neutral_fallback_when_core_signals_missing(self, engine):
        assessment = engine.assess(
            hrv_rmssd=None,
            sleep_hours=None,
            srpe_fatigue=None,
            pain_score=9.0,
            hrv_history=[45, 46, 44, 47, 48, 46, 45, 47, 46, 45],
            sleep_history=[7.2, 7.1, 7.0, 7.3, 7.1, 7.2, 7.0, 7.1, 7.2, 7.0],
            srpe_history=[4.0, 4.2, 4.1, 4.0, 4.3, 4.1, 4.2, 4.0, 4.1, 4.2],
            pain_history=[2.0, 2.2, 2.1, 2.0, 2.1, 2.2, 2.0, 2.1, 2.2, 2.0],
            recent_negative_counts=[3],
            hours_since_last_hard_override=6,
        )

        assert assessment.score == 50.0
        assert assessment.level == "green"
        assert assessment.hard_override_allowed is False
        assert assessment.negative_signals_count == 0
        assert "readiness_neutral_fallback_missing_core_signals" in assessment.flags
