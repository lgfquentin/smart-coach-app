"""
Tests for feature_engineering: verifies that enriched features are computed correctly.
"""
import pytest
import numpy as np
import pandas as pd

from src.features.feature_engineering import compute_training_features, get_feature_columns, robust_rolling_zscore


class TestComputeTrainingFeatures:
    def test_output_has_all_expected_columns(self, daily_metrics_df):
        result = compute_training_features(daily_metrics_df)
        expected_cols = get_feature_columns()
        for col in expected_cols:
            assert col in result.columns, f"Missing column: {col}"

    def test_output_length_matches_input(self, daily_metrics_df):
        result = compute_training_features(daily_metrics_df)
        assert len(result) == len(daily_metrics_df)

    def test_acwr_bounded(self, daily_metrics_df):
        result = compute_training_features(daily_metrics_df)
        assert result["acwr"].min() >= 0
        assert result["acwr"].max() <= 5

    def test_monotony_bounded(self, daily_metrics_df):
        result = compute_training_features(daily_metrics_df)
        assert result["monotony"].min() >= 0
        assert result["monotony"].max() <= 10

    def test_days_since_rest_non_negative(self, daily_metrics_df):
        result = compute_training_features(daily_metrics_df)
        assert (result["days_since_rest"] >= 0).all()

    def test_day_of_week_range(self, daily_metrics_df):
        result = compute_training_features(daily_metrics_df)
        assert result["day_of_week"].min() >= 0
        assert result["day_of_week"].max() <= 6

    def test_is_weekend_binary(self, daily_metrics_df):
        result = compute_training_features(daily_metrics_df)
        assert set(result["is_weekend"].unique()).issubset({0, 1})

    def test_lag_features_shifted_correctly(self, daily_metrics_df):
        result = compute_training_features(daily_metrics_df)
        # load_lag_1 at index i should equal load_total at index i-1
        for i in range(1, min(10, len(result))):
            expected = result["load_total"].iloc[i - 1]
            actual = result["load_lag_1"].iloc[i]
            assert abs(actual - expected) < 1e-6, f"Lag mismatch at index {i}"

    def test_ctl_delta_is_diff(self, daily_metrics_df):
        result = compute_training_features(daily_metrics_df)
        # ctl_delta_1d should be ctl[i] - ctl[i-1]
        for i in range(1, min(10, len(result))):
            expected = result["ctl"].iloc[i] - result["ctl"].iloc[i - 1]
            actual = result["ctl_delta_1d"].iloc[i]
            assert abs(actual - expected) < 1e-6

    def test_strain_equals_load7d_times_monotony(self, daily_metrics_df):
        result = compute_training_features(daily_metrics_df)
        # Strain should be load_7d_sum * monotony
        computed_strain = result["load_7d_sum"] * result["monotony"]
        diff = (result["strain"] - computed_strain).abs()
        assert diff.max() < 1e-6

    def test_no_nan_in_lag_after_warmup(self, daily_metrics_df):
        """After 7 days (max lag), there should be no NaN in lag features."""
        result = compute_training_features(daily_metrics_df)
        for lag in [1, 2, 3, 7]:
            col = f"load_lag_{lag}"
            assert not result[col].iloc[lag:].isna().any(), f"NaN found in {col} after warmup"

    def test_does_not_mutate_input(self, daily_metrics_df):
        original_cols = list(daily_metrics_df.columns)
        original_len = len(daily_metrics_df)
        compute_training_features(daily_metrics_df)
        assert list(daily_metrics_df.columns) == original_cols
        assert len(daily_metrics_df) == original_len

    def test_load_split_defaults_to_total(self, daily_metrics_df):
        result = compute_training_features(daily_metrics_df)
        diff_met = (result["metabolic_load"] - result["load_total"]).abs().max()
        diff_mech = (result["mechanical_load"] - result["load_total"]).abs().max()
        assert diff_met < 1e-9
        assert diff_mech < 1e-9

    def test_zscore_baseline_uses_only_past(self):
        n = 25
        df = pd.DataFrame({
            "date": pd.date_range("2025-01-01", periods=n, freq="D"),
            "load_total": np.arange(1, n + 1, dtype=float),
            "ctl": np.arange(10, 10 + n, dtype=float),
            "atl": np.arange(20, 20 + n, dtype=float),
            "tsb": np.zeros(n, dtype=float),
        })
        result = compute_training_features(df)
        i = 20
        hist = df["load_total"].iloc[i - 14:i]
        median = np.median(hist.values)
        mad = np.median(np.abs(hist.values - median))
        scale = 1.4826 * mad
        expected = (df["load_total"].iloc[i] - median) / scale
        assert abs(result["load_total_z14"].iloc[i] - expected) < 1e-6

    def test_robust_zscore_dampens_single_outlier(self):
        s = pd.Series([50.0] * 20 + [500.0] + [50.0] * 10)
        z = robust_rolling_zscore(s, window=14, min_periods=5)
        assert z.iloc[20] <= 5.0


class TestGetFeatureColumns:
    def test_returns_list(self):
        cols = get_feature_columns()
        assert isinstance(cols, list)
        assert len(cols) > 0

    def test_no_duplicates(self):
        cols = get_feature_columns()
        assert len(cols) == len(set(cols))

    def test_contains_core_columns(self):
        cols = get_feature_columns()
        for core in ["ctl", "atl", "load_total", "acwr", "monotony"]:
            assert core in cols
