"""
Tests for PowerEstimator: physics-based power estimation and HR-based imputation.
"""
import pytest
import numpy as np
import pandas as pd

from src.features.imputation import PowerEstimator, StatisticalImputer


@pytest.fixture
def estimator():
    return PowerEstimator(weight_kg=80, cda=0.35, crr=0.005)


# ===== Physics-based estimation =====

class TestPhysicsEstimation:
    def test_flat_road_power_positive(self, estimator):
        """Riding on flat road at 30km/h should require positive power."""
        df = pd.DataFrame({
            "speed_kmh": [30.0, 30.0, 30.0],
            "altitude": [100.0, 100.0, 100.0],  # flat
        })
        watts = estimator.estimate_from_physics(df)
        # Skip first row (NaN from diff), check rest
        assert all(watts.iloc[1:] > 0)

    def test_climbing_higher_power_than_flat(self, estimator):
        """Climbing at same speed requires more power than flat."""
        df_flat = pd.DataFrame({
            "speed_kmh": [25.0, 25.0, 25.0, 25.0, 25.0],
            "altitude": [100.0, 100.0, 100.0, 100.0, 100.0],
        })
        df_climb = pd.DataFrame({
            "speed_kmh": [25.0, 25.0, 25.0, 25.0, 25.0],
            "altitude": [100.0, 100.5, 101.0, 101.5, 102.0],  # ~7% grade at 25km/h
        })
        w_flat = estimator.estimate_from_physics(df_flat)
        w_climb = estimator.estimate_from_physics(df_climb)
        # Compare from index 1 onward (index 0 has NaN diff)
        assert w_climb.iloc[2] > w_flat.iloc[2]

    def test_higher_speed_more_aero_power(self, estimator):
        """Aero power scales with v^3, so faster = much more power."""
        df_slow = pd.DataFrame({
            "speed_kmh": [20.0, 20.0, 20.0],
            "altitude": [100.0, 100.0, 100.0],
        })
        df_fast = pd.DataFrame({
            "speed_kmh": [40.0, 40.0, 40.0],
            "altitude": [100.0, 100.0, 100.0],
        })
        w_slow = estimator.estimate_from_physics(df_slow)
        w_fast = estimator.estimate_from_physics(df_fast)
        # At constant altitude (flat), comparing index 1
        assert w_fast.iloc[1] > w_slow.iloc[1] * 3  # v^3 scaling

    def test_power_non_negative(self, estimator):
        """Estimated power should never be negative (clipped)."""
        df = pd.DataFrame({
            "speed_kmh": [30.0, 15.0, 45.0, 5.0],
            "altitude": [100.0, 100.0, 99.5, 99.0],  # downhill
        })
        watts = estimator.estimate_from_physics(df)
        assert all(watts >= 0)

    def test_heavier_rider_more_power(self):
        """Heavier rider needs more power on a climb."""
        df = pd.DataFrame({
            "speed_kmh": [20.0, 20.0, 20.0],
            "altitude": [100.0, 100.5, 101.0],
        })
        est_light = PowerEstimator(weight_kg=65)
        est_heavy = PowerEstimator(weight_kg=90)
        w_light = est_light.estimate_from_physics(df)
        w_heavy = est_heavy.estimate_from_physics(df)
        assert w_heavy.iloc[2] > w_light.iloc[2]

    def test_no_altitude_uses_zero_grade(self, estimator):
        """Without altitude column, grade should be 0 (flat assumption)."""
        df = pd.DataFrame({
            "speed_kmh": [30.0, 30.0, 30.0],
        })
        watts = estimator.estimate_from_physics(df)
        assert all(watts >= 0)


# ===== HR-based estimation =====

class TestHREstimation:
    def test_returns_none_without_model(self, estimator):
        df = pd.DataFrame({"heart_rate": [140, 150, 160]})
        result = estimator.estimate_from_heart_rate(df, profile_model=None)
        assert result is None

    def test_returns_none_without_hr_column(self, estimator):
        df = pd.DataFrame({"power": [200, 210, 220]})
        result = estimator.estimate_from_heart_rate(df, profile_model=None)
        assert result is None


# ===== StatisticalImputer =====

class TestStatisticalImputer:
    def test_train_model_with_enough_data(self):
        """Should return a fitted model given enough HR/Power pairs."""
        rng = np.random.default_rng(42)
        n = 500
        hr = rng.uniform(100, 180, n)
        power = 2.5 * hr - 100 + rng.normal(0, 10, n)
        df = pd.DataFrame({"heart_rate": hr, "power": power})

        imputer = StatisticalImputer()
        model = imputer.train_hr_power_model(df)
        assert model is not None
        # Prediction should be roughly linear
        pred = model.predict([[150]])[0]
        expected = 2.5 * 150 - 100
        assert abs(pred - expected) < 20

    def test_train_model_insufficient_data(self):
        """Should return None with too few data points."""
        df = pd.DataFrame({"heart_rate": [140, 150], "power": [200, 210]})
        imputer = StatisticalImputer()
        model = imputer.train_hr_power_model(df)
        assert model is None
