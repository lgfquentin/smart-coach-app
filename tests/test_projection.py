"""
Tests for ProjectionEngine: Banister forward simulation & inverse planning.
"""
import pytest
import numpy as np

from src.features.projection import ProjectionEngine


@pytest.fixture
def engine():
    return ProjectionEngine()


# ===== Forward simulation (forecast_pmc) =====

class TestForecastPMC:
    def test_returns_correct_columns(self, engine):
        plan = [80.0] * 7
        df = engine.forecast_pmc(50, 60, plan)
        assert set(df.columns) == {"CTL", "ATL", "TSB"}
        assert len(df) == 7

    def test_zero_load_ctl_decays(self, engine):
        """Zero training should make CTL decay."""
        plan = [0.0] * 30
        df = engine.forecast_pmc(60, 60, plan)
        assert df["CTL"].iloc[-1] < 60

    def test_high_load_raises_ctl(self, engine):
        """Consistent high training should raise CTL."""
        plan = [120.0] * 30
        df = engine.forecast_pmc(50, 50, plan)
        assert df["CTL"].iloc[-1] > 50

    def test_atl_reacts_faster_than_ctl(self, engine):
        """After rest, ATL should drop faster than CTL."""
        plan = [0.0] * 14
        df = engine.forecast_pmc(80, 80, plan)
        # After 14 days rest, ATL should be much lower relative to start than CTL
        ctl_ratio = df["CTL"].iloc[-1] / 80
        atl_ratio = df["ATL"].iloc[-1] / 80
        assert atl_ratio < ctl_ratio

    def test_tsb_equals_ctl_minus_atl(self, engine):
        plan = [80.0] * 14
        df = engine.forecast_pmc(50, 70, plan)
        diff = (df["CTL"] - df["ATL"]) - df["TSB"]
        assert diff.abs().max() < 0.02  # rounding tolerance from round(..., 2) in forecast_pmc

    def test_single_day(self, engine):
        df = engine.forecast_pmc(50, 50, [100.0])
        assert len(df) == 1
        assert df["CTL"].iloc[0] > 50  # Load > CTL, so CTL rises

    def test_taper_raises_tsb(self, engine):
        """Classic taper: reduce load from high → TSB should rise."""
        # Build fitness first
        build = [100.0] * 30
        df_build = engine.forecast_pmc(40, 40, build)
        ctl_after_build = df_build["CTL"].iloc[-1]
        atl_after_build = df_build["ATL"].iloc[-1]

        # Taper
        taper = [30.0] * 14
        df_taper = engine.forecast_pmc(ctl_after_build, atl_after_build, taper)
        assert df_taper["TSB"].iloc[-1] > df_build["TSB"].iloc[-1]


# ===== Banister inversion (calculate_required_tss) =====

class TestInversion:
    def test_maintain_ctl_requires_ctl_level_load(self, engine):
        """To maintain CTL=80, required TSS should be ~80."""
        required = engine.calculate_required_tss(80, 80)
        assert abs(required - 80.0) < 1.0

    def test_increase_ctl_requires_higher_load(self, engine):
        """To increase CTL from 50 to 55, need TSS > 50."""
        required = engine.calculate_required_tss(50, 55)
        assert required > 50

    def test_decrease_ctl_allows_lower_load(self, engine):
        """To decrease CTL from 80 to 70, load can be lower."""
        required = engine.calculate_required_tss(80, 70)
        assert required < 80

    def test_roundtrip_inversion(self, engine):
        """Inversion then forward should land on target CTL."""
        current_ctl = 60.0
        target_ctl = 65.0
        required = engine.calculate_required_tss(current_ctl, target_ctl)

        # Simulate 1 day with that TSS
        df = engine.forecast_pmc(current_ctl, 50, [required])
        # CTL after 1 day should be close to target
        assert abs(df["CTL"].iloc[0] - target_ctl) < 0.5

    def test_required_tss_non_negative(self, engine):
        """Even with very low target, TSS should be >= 0."""
        required = engine.calculate_required_tss(100, 10)
        assert required >= 0


# ===== Linear path prescription =====

class TestPrescribeLinearPath:
    def test_plan_length(self, engine):
        plan = engine.prescribe_linear_path(50, 60, 14)
        assert len(plan) == 14

    def test_plan_reaches_target(self, engine):
        """Following the prescribed plan should reach target CTL."""
        current_ctl = 50
        target_ctl = 65
        plan = engine.prescribe_linear_path(current_ctl, target_ctl, 21)
        df = engine.forecast_pmc(current_ctl, 50, plan)
        # Should land close to target
        assert abs(df["CTL"].iloc[-1] - target_ctl) < 2.0

    def test_all_tss_non_negative(self, engine):
        plan = engine.prescribe_linear_path(50, 60, 14)
        assert all(t >= 0 for t in plan)

    def test_ramp_direction(self, engine):
        """Increasing CTL target should yield generally increasing TSS values."""
        plan = engine.prescribe_linear_path(40, 70, 28)
        # Not necessarily strictly increasing, but later values should be higher on average
        first_week_avg = np.mean(plan[:7])
        last_week_avg = np.mean(plan[-7:])
        assert last_week_avg > first_week_avg
