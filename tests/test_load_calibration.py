import pandas as pd

from src.features.load_calibration import MechanicalLoadCalibrator


class TestMechanicalLoadCalibrator:
    def test_returns_conservative_when_insufficient_data(self):
        calibrator = MechanicalLoadCalibrator(min_samples=8)
        df = pd.DataFrame({
            "start_time": pd.date_range("2025-01-01", periods=3, freq="D"),
            "sport": ["running", "running", "running"],
            "tss": [50.0, 52.0, 48.0],
            "trimp": [45.0, 44.0, 43.0],
        })
        result = calibrator.calibrate(df, sport="running", as_of_date=pd.Timestamp("2025-02-01").date())
        assert result.conservative_mode is True
        assert result.confidence < 0.55

    def test_running_factor_is_calibrated_and_bounded(self):
        calibrator = MechanicalLoadCalibrator(min_samples=8)
        df = pd.DataFrame({
            "start_time": pd.date_range("2025-01-01", periods=20, freq="D"),
            "sport": ["running"] * 20,
            "tss": [70 + i for i in range(20)],
            "trimp": [60 + i * 0.8 for i in range(20)],
        })
        result = calibrator.calibrate(df, sport="running", as_of_date=pd.Timestamp("2025-03-01").date())
        assert 0.9 <= result.mechanical_factor <= 1.35
        assert 0.0 <= result.confidence <= 1.0
        assert result.sample_size > 0

    def test_calibration_uses_only_past_samples(self):
        calibrator = MechanicalLoadCalibrator(min_samples=8)
        base = pd.DataFrame({
            "start_time": pd.date_range("2025-01-01", periods=12, freq="D"),
            "sport": ["running"] * 12,
            "tss": [80.0] * 12,
            "trimp": [70.0] * 12,
        })
        future_outlier = pd.DataFrame({
            "start_time": [pd.Timestamp("2026-01-01")],
            "sport": ["running"],
            "tss": [300.0],
            "trimp": [30.0],
        })
        df = pd.concat([base, future_outlier], ignore_index=True)

        result_with_future = calibrator.calibrate(df, sport="running", as_of_date=pd.Timestamp("2025-02-01").date())
        result_without_future = calibrator.calibrate(base, sport="running", as_of_date=pd.Timestamp("2025-02-01").date())

        assert abs(result_with_future.mechanical_factor - result_without_future.mechanical_factor) < 1e-9
