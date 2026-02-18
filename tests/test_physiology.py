"""
Tests for PhysiologyEngine: NP, TSS, PMC, TRIMP, universal_load.
These are the core IP calculations — correctness here is critical.
"""
import pytest
import numpy as np
import pandas as pd

from src.features.physiology import PhysiologyEngine


@pytest.fixture
def engine():
    return PhysiologyEngine()


# ===== Normalized Power =====

class TestNormalizedPower:
    def test_constant_power_np_equals_average(self, engine, constant_power_1h):
        """NP of constant power should equal the average power."""
        np_val = engine.calculate_normalized_power(constant_power_1h)
        assert abs(np_val - 200.0) < 0.1, f"NP={np_val}, expected ~200"

    def test_variable_power_np_higher_than_average(self, engine, variable_power_1h):
        """NP of variable power must be higher than average power (Jensen's inequality)."""
        np_val = engine.calculate_normalized_power(variable_power_1h)
        avg = variable_power_1h.mean()
        assert np_val > avg, f"NP={np_val} should be > avg={avg}"

    def test_empty_series_returns_zero(self, engine):
        np_val = engine.calculate_normalized_power(pd.Series([], dtype=float))
        assert np_val == 0

    def test_short_series_returns_mean(self, engine):
        """Series shorter than 30s should return plain mean."""
        short = pd.Series([200.0] * 20)
        np_val = engine.calculate_normalized_power(short)
        assert abs(np_val - 200.0) < 0.1

    def test_all_zeros(self, engine):
        np_val = engine.calculate_normalized_power(pd.Series([0.0] * 100))
        assert np_val == 0 or abs(np_val) < 0.01

    def test_np_is_positive(self, engine, variable_power_1h):
        np_val = engine.calculate_normalized_power(variable_power_1h)
        assert np_val >= 0


# ===== TSS =====

class TestTSS:
    def test_1h_at_ftp_equals_100(self, engine):
        """1 hour at FTP should produce TSS = 100."""
        tss = engine.calculate_tss(normalized_power=250, duration_sec=3600, ftp=250)
        assert abs(tss - 100.0) < 0.1, f"TSS={tss}, expected 100"

    def test_2h_at_ftp_equals_200(self, engine):
        """2 hours at FTP should produce TSS = 200."""
        tss = engine.calculate_tss(normalized_power=250, duration_sec=7200, ftp=250)
        assert abs(tss - 200.0) < 0.1

    def test_half_ftp_lower_tss(self, engine):
        """Half FTP for 1 hour → TSS = (3600 * 125 * 0.5) / (250 * 3600) * 100 = 25."""
        tss = engine.calculate_tss(normalized_power=125, duration_sec=3600, ftp=250)
        assert abs(tss - 25.0) < 0.1

    def test_zero_ftp_returns_zero(self, engine):
        tss = engine.calculate_tss(normalized_power=200, duration_sec=3600, ftp=0)
        assert tss == 0

    def test_tss_positive(self, engine):
        tss = engine.calculate_tss(normalized_power=200, duration_sec=3600, ftp=250)
        assert tss > 0

    def test_higher_np_means_higher_tss(self, engine):
        tss_low = engine.calculate_tss(normalized_power=200, duration_sec=3600, ftp=250)
        tss_high = engine.calculate_tss(normalized_power=280, duration_sec=3600, ftp=250)
        assert tss_high > tss_low


# ===== PMC (CTL / ATL / TSB) =====

class TestPMC:
    def test_pmc_returns_correct_columns(self, engine, daily_load_series_60d):
        pmc = engine.calculate_pmc(daily_load_series_60d)
        assert set(pmc.columns) == {"CTL", "ATL", "TSB"}

    def test_pmc_length_matches_input(self, engine, daily_load_series_60d):
        pmc = engine.calculate_pmc(daily_load_series_60d)
        assert len(pmc) == len(daily_load_series_60d)

    def test_tsb_equals_ctl_minus_atl(self, engine, daily_load_series_60d):
        pmc = engine.calculate_pmc(daily_load_series_60d)
        diff = (pmc["CTL"] - pmc["ATL"]) - pmc["TSB"]
        assert diff.abs().max() < 1e-10

    def test_atl_responds_faster_than_ctl(self, engine):
        """After a big load spike, ATL should rise faster than CTL."""
        loads = pd.Series([0.0] * 30 + [200.0] * 7)
        pmc = engine.calculate_pmc(loads)
        # After the spike, ATL should be higher than CTL
        assert pmc["ATL"].iloc[-1] > pmc["CTL"].iloc[-1]

    def test_constant_load_converges(self, engine):
        """With constant daily load, CTL and ATL should converge to that load."""
        constant_load = 80.0
        loads = pd.Series([constant_load] * 200)
        pmc = engine.calculate_pmc(loads)
        assert abs(pmc["CTL"].iloc[-1] - constant_load) < 1.0
        assert abs(pmc["ATL"].iloc[-1] - constant_load) < 0.1

    def test_zero_load_ctl_decays(self, engine):
        """CTL should decay toward 0 with no training."""
        loads = pd.Series([100.0] * 60 + [0.0] * 60)
        pmc = engine.calculate_pmc(loads)
        assert pmc["CTL"].iloc[-1] < pmc["CTL"].iloc[59]


# ===== TRIMP =====

class TestTRIMP:
    def test_trimp_positive_for_valid_input(self, engine):
        hr = pd.Series([140.0] * 60)  # 60 seconds of HR data
        trimp = engine.calculate_trimp(hr, duration_min=60, hr_rest=50, hr_max=190)
        assert trimp > 0

    def test_trimp_zero_for_empty_series(self, engine):
        trimp = engine.calculate_trimp(pd.Series([], dtype=float), 60, 50, 190)
        assert trimp == 0

    def test_higher_hr_means_higher_trimp(self, engine):
        hr_low = pd.Series([120.0] * 60)
        hr_high = pd.Series([170.0] * 60)
        trimp_low = engine.calculate_trimp(hr_low, 60, 50, 190)
        trimp_high = engine.calculate_trimp(hr_high, 60, 50, 190)
        assert trimp_high > trimp_low

    def test_longer_duration_higher_trimp(self, engine):
        hr = pd.Series([140.0] * 60)
        trimp_30 = engine.calculate_trimp(hr, 30, 50, 190)
        trimp_60 = engine.calculate_trimp(hr, 60, 50, 190)
        assert trimp_60 > trimp_30

    def test_male_female_weighting_differs(self, engine):
        hr = pd.Series([150.0] * 60)
        trimp_m = engine.calculate_trimp(hr, 60, 50, 190, gender='male')
        trimp_f = engine.calculate_trimp(hr, 60, 50, 190, gender='female')
        assert trimp_m != trimp_f


# ===== Universal Load =====

class TestUniversalLoad:
    def test_cycling_with_power_uses_tss(self, engine, cyclist_profile):
        """Cycling with power column should compute TSS from NP."""
        power = [200.0] * 3600
        df = pd.DataFrame({"power": power})
        load = engine.calculate_universal_load(df, "cycling", cyclist_profile)
        # 1h at 200W with FTP=250 → TSS ~64
        assert 50 < load < 80

    def test_running_with_speed(self, engine, runner_profile):
        """Running with speed data should produce rTSS."""
        df = pd.DataFrame({"speed": [3.5] * 3600})  # ~4:45/km
        load = engine.calculate_universal_load(df, "running", runner_profile)
        assert load > 0

    def test_hr_only_uses_trimp(self, engine, cyclist_profile):
        """Sport with only HR data should fall back to TRIMP."""
        df = pd.DataFrame({"heart_rate": [145.0] * 3600})
        load = engine.calculate_universal_load(df, "football", cyclist_profile)
        assert load > 0

    def test_no_data_fallback(self, engine, cyclist_profile):
        """No sensor data should return duration-based fallback."""
        df = pd.DataFrame({"some_col": [1.0] * 3600})
        load = engine.calculate_universal_load(df, "swimming", cyclist_profile)
        assert load > 0  # duration_min * 0.5


# ===== Pace conversion =====

class TestPaceConversion:
    def test_pace_to_ms_4min30(self, engine):
        """4:30/km = 1000/270 = 3.703 m/s."""
        speed = engine.pace_to_ms(4, 30)
        assert abs(speed - 3.703) < 0.01

    def test_pace_to_ms_zero(self, engine):
        assert engine.pace_to_ms(0, 0) == 0


class TestLoadSplit:
    def test_running_has_higher_mechanical_than_metabolic(self, engine):
        split = engine.split_metabolic_mechanical_load(100, "running", "threshold")
        assert split["mechanical_load"] > split["metabolic_load"]

    def test_cycling_has_lower_mechanical_than_metabolic(self, engine):
        split = engine.split_metabolic_mechanical_load(100, "cycling", "endurance")
        assert split["mechanical_load"] < split["metabolic_load"]
