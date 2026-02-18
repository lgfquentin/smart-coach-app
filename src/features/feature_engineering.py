"""
Feature engineering module for ML models.
Generates rich features from daily_metrics and activity data for XGBoost training.
"""
import numpy as np
import pandas as pd
import logging

logger = logging.getLogger(__name__)


def _rolling_mad(values):
    arr = np.asarray(values, dtype=float)
    if arr.size == 0:
        return np.nan
    med = np.nanmedian(arr)
    return float(np.nanmedian(np.abs(arr - med)))


def robust_rolling_zscore(series: pd.Series, window: int = 14, min_periods: int = 5) -> pd.Series:
    """
    Robust individualized z-score using historical median/MAD.
    Anti-leakage by construction: baseline at t uses series.shift(1) only.
    """
    s = pd.to_numeric(series, errors='coerce').astype(float)
    hist = s.shift(1)

    rolling_median = hist.rolling(window, min_periods=min_periods).median()
    rolling_mad = hist.rolling(window, min_periods=min_periods).apply(_rolling_mad, raw=True)
    robust_scale = 1.4826 * rolling_mad

    # Fallback scale if MAD is zero on flat segments.
    rolling_std = hist.rolling(window, min_periods=min_periods).std(ddof=1)
    scale = robust_scale.where(robust_scale > 1e-6, rolling_std)

    z = (s - rolling_median) / scale.replace(0, np.nan)
    return z.clip(-5, 5).fillna(0)


def compute_training_features(df: pd.DataFrame) -> pd.DataFrame:
    """
    Enriches a daily metrics DataFrame with advanced training features.

    Input columns expected: date, load_total, ctl, atl, tsb
    Output: DataFrame with many additional features suitable for ML.
    """
    df = df.copy()

    # Ensure date column is datetime and sorted
    if 'date' in df.columns:
        df['date'] = pd.to_datetime(df['date'])
        df = df.sort_values('date').reset_index(drop=True)

    # --- 1. Basic derived metrics ---
    df['tsb'] = df['ctl'] - df['atl']

    # Explicit split for metabolic vs mechanical load.
    # If upstream columns exist, use them; otherwise keep backward-compatible defaults.
    df['metabolic_load'] = pd.to_numeric(
        df['metabolic_load'], errors='coerce'
    ) if 'metabolic_load' in df.columns else pd.to_numeric(df['load_total'], errors='coerce')
    df['mechanical_load'] = pd.to_numeric(
        df['mechanical_load'], errors='coerce'
    ) if 'mechanical_load' in df.columns else pd.to_numeric(df['load_total'], errors='coerce')
    df['mech_to_met_ratio'] = (
        df['mechanical_load'] / df['metabolic_load'].replace(0, np.nan)
    ).clip(0, 3).fillna(1)

    # Acute:Chronic Workload Ratio (ACWR) - injury risk indicator
    # ACWR > 1.5 = danger zone, < 0.8 = detraining
    df['acwr'] = df['atl'] / df['ctl'].replace(0, np.nan)
    df['acwr'] = df['acwr'].clip(0, 5).fillna(0)

    # --- 2. Rolling load features (periodization context) ---
    # Weekly cumulative load (7-day rolling sum)
    df['load_7d_sum'] = df['load_total'].rolling(7, min_periods=1).sum()

    # Previous week load (for week-over-week comparison)
    df['load_7d_sum_prev'] = df['load_7d_sum'].shift(7)

    # Week-over-week load change ratio
    df['load_wow_ratio'] = df['load_7d_sum'] / df['load_7d_sum_prev'].replace(0, np.nan)
    df['load_wow_ratio'] = df['load_wow_ratio'].clip(0, 5).fillna(1)

    # 3-day rolling average load (micro-cycle context)
    df['load_3d_avg'] = df['load_total'].rolling(3, min_periods=1).mean()

    # 14-day rolling sum (mesocycle)
    df['load_14d_sum'] = df['load_total'].rolling(14, min_periods=1).sum()

    # --- 3. Load variability (monotony & strain) ---
    # Training Monotony = mean(daily_load_7d) / std(daily_load_7d)
    load_7d_mean = df['load_total'].rolling(7, min_periods=3).mean()
    load_7d_std = df['load_total'].rolling(7, min_periods=3).std()
    df['monotony'] = load_7d_mean / load_7d_std.replace(0, np.nan)
    df['monotony'] = df['monotony'].clip(0, 10).fillna(0)

    # Training Strain = weekly_load * monotony
    df['strain'] = df['load_7d_sum'] * df['monotony']

    # Load standard deviation (7-day window) - variation indicator
    df['load_7d_std'] = load_7d_std.fillna(0)

    # --- 4. Recovery indicators ---
    # Days since last rest day (load < 20 TSS)
    df['is_rest_day'] = (df['load_total'] < 20).astype(int)
    df['days_since_rest'] = 0
    counter = 0
    for i in range(len(df)):
        if df.iloc[i]['is_rest_day']:
            counter = 0
        else:
            counter += 1
        df.iloc[i, df.columns.get_loc('days_since_rest')] = counter

    # Consecutive training days (without rest)
    df['consecutive_training'] = df['days_since_rest']

    # --- 5. Temporal features ---
    if 'date' in df.columns:
        df['day_of_week'] = pd.to_datetime(df['date']).dt.dayofweek  # 0=Mon, 6=Sun
        df['is_weekend'] = (df['day_of_week'] >= 5).astype(int)

    # --- 6. Rate of change features ---
    # CTL momentum (1-day change)
    df['ctl_delta_1d'] = df['ctl'].diff(1).fillna(0)

    # ATL momentum
    df['atl_delta_1d'] = df['atl'].diff(1).fillna(0)

    # TSB trend (3-day regression slope)
    df['tsb_trend_3d'] = df['tsb'].rolling(3, min_periods=2).apply(
        lambda x: np.polyfit(range(len(x)), x, 1)[0] if len(x) >= 2 else 0,
        raw=False
    ).fillna(0)

    # CTL 7-day trend
    df['ctl_trend_7d'] = df['ctl'].rolling(7, min_periods=3).apply(
        lambda x: np.polyfit(range(len(x)), x, 1)[0] if len(x) >= 2 else 0,
        raw=False
    ).fillna(0)

    # --- 7. Lag features ---
    for lag in [1, 2, 3, 7]:
        df[f'load_lag_{lag}'] = df['load_total'].shift(lag).fillna(0)
        df[f'tsb_lag_{lag}'] = df['tsb'].shift(lag).fillna(0)

    # --- 8. Individualized robust z-score baselines (no leakage) ---
    # Baseline at day t uses only data up to t-1 via shift(1).
    baseline_window = 14
    for metric in ['ctl', 'atl', 'tsb', 'load_total', 'metabolic_load', 'mechanical_load']:
        df[f'{metric}_z14'] = robust_rolling_zscore(
            df[metric],
            window=baseline_window,
            min_periods=5,
        )

    df['load_balance_z14'] = (
        df['mechanical_load_z14'] - df['metabolic_load_z14']
    ).clip(-5, 5)

    # Drop helper columns
    df = df.drop(columns=['is_rest_day'], errors='ignore')

    return df


def get_feature_columns():
    """Returns the list of feature column names used by the enriched model."""
    return [
        # Core PMC
        'ctl', 'atl', 'load_total',
        # Load split
        'metabolic_load', 'mechanical_load', 'mech_to_met_ratio',
        # Derived PMC
        'acwr',
        # Rolling loads
        'load_7d_sum', 'load_wow_ratio', 'load_3d_avg', 'load_14d_sum',
        # Variability
        'monotony', 'strain', 'load_7d_std',
        # Recovery
        'days_since_rest', 'consecutive_training',
        # Temporal
        'day_of_week', 'is_weekend',
        # Rate of change
        'ctl_delta_1d', 'atl_delta_1d', 'tsb_trend_3d', 'ctl_trend_7d',
        # Lags
        'load_lag_1', 'load_lag_2', 'load_lag_3', 'load_lag_7',
        'tsb_lag_1', 'tsb_lag_2', 'tsb_lag_3', 'tsb_lag_7',
        # Individualized z-score baselines
        'ctl_z14', 'atl_z14', 'tsb_z14', 'load_total_z14',
        'metabolic_load_z14', 'mechanical_load_z14', 'load_balance_z14',
    ]
