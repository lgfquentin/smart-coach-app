import numpy as np
import pandas as pd

from src.scripts.train_model import strict_chronological_split, compute_calibration_metrics


class TestChronologicalValidation:
    def test_split_is_strictly_temporal(self):
        df = pd.DataFrame({
            "date": pd.date_range("2025-01-01", periods=30, freq="D"),
            "x": np.arange(30),
            "target_tsb": np.arange(30) * 0.1,
        })
        train_df, val_df, leakage_free, train_end, val_start = strict_chronological_split(df, train_ratio=0.8)
        assert leakage_free is True
        assert train_end < val_start
        assert len(train_df) + len(val_df) == len(df)

    def test_split_sorts_dates_before_splitting(self):
        df = pd.DataFrame({
            "date": pd.to_datetime(["2025-01-03", "2025-01-01", "2025-01-02", "2025-01-04"]),
            "x": [3, 1, 2, 4],
            "target_tsb": [0.3, 0.1, 0.2, 0.4],
        })
        train_df, val_df, leakage_free, train_end, val_start = strict_chronological_split(df, train_ratio=0.75)
        assert leakage_free is True
        assert train_end < val_start
        assert train_df["date"].is_monotonic_increasing
        assert val_df["date"].is_monotonic_increasing

    def test_calibration_metrics_are_bounded(self):
        y_true = np.array([1.0, 2.0, 3.0, 4.0])
        y_pred = np.array([1.1, 1.9, 2.8, 4.3])
        train_abs_residuals = np.array([0.1, 0.2, 0.15, 0.25, 0.3])
        metrics = compute_calibration_metrics(y_true, y_pred, train_abs_residuals)
        assert 0.0 <= metrics["pi80_coverage"] <= 1.0
        assert 0.0 <= metrics["pi95_coverage"] <= 1.0
