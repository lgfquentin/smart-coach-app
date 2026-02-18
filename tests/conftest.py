"""
Shared fixtures for SmartCoach test suite.
"""
import sys
import os
import pytest
import numpy as np
import pandas as pd

# Add project root to Python path so `src.xxx` imports work
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ---------- User profile fixtures ----------

@pytest.fixture
def cyclist_profile():
    """Standard cyclist profile for testing."""
    return {
        "ftp": 250,
        "hr_rest": 50,
        "hr_max": 190,
        "weight_kg": 75,
    }


@pytest.fixture
def runner_profile():
    """Standard runner profile for testing."""
    return {
        "threshold_pace_min": 4,
        "threshold_pace_sec": 30,
        "hr_rest": 48,
        "hr_max": 185,
    }


# ---------- Data fixtures ----------

@pytest.fixture
def constant_power_1h():
    """1 hour of constant 200W power data at 1Hz."""
    return pd.Series([200.0] * 3600)


@pytest.fixture
def variable_power_1h():
    """1 hour of variable power (intervals) at 1Hz."""
    rng = np.random.default_rng(42)
    # 6x (5min hard / 5min easy)
    power = []
    for _ in range(6):
        power.extend([280.0] * 300)  # 5min @ 280W
        power.extend([150.0] * 300)  # 5min @ 150W
    return pd.Series(power)


@pytest.fixture
def daily_load_series_60d():
    """60 days of realistic daily TSS values."""
    rng = np.random.default_rng(42)
    dates = pd.date_range("2025-01-01", periods=60, freq="D")
    # Pattern: ~5 training days + 2 rest days per week
    loads = []
    for i in range(60):
        dow = i % 7
        if dow in [5, 6]:  # Weekend rest
            loads.append(rng.uniform(0, 20))
        else:
            loads.append(rng.uniform(50, 120))
    return pd.Series(loads, index=dates)


@pytest.fixture
def daily_metrics_df():
    """DataFrame mimicking daily_metrics table output for feature engineering."""
    rng = np.random.default_rng(42)
    n_days = 90
    dates = pd.date_range("2025-01-01", periods=n_days, freq="D")

    loads = []
    for i in range(n_days):
        dow = i % 7
        if dow in [5, 6]:
            loads.append(rng.uniform(0, 20))
        else:
            loads.append(rng.uniform(40, 130))

    # Simulate CTL/ATL via simple EWM
    load_s = pd.Series(loads)
    ctl = load_s.ewm(span=42, adjust=False).mean()
    atl = load_s.ewm(span=7, adjust=False).mean()

    return pd.DataFrame({
        "date": dates,
        "load_total": loads,
        "ctl": ctl.values,
        "atl": atl.values,
        "tsb": (ctl - atl).values,
    })
