import os
import sys
import logging
import json
import numpy as np
import pandas as pd
from pathlib import Path
from sklearn.metrics import mean_absolute_error, mean_squared_error

# Add root to path
sys.path.append(os.getcwd())

from src.database.client import DatabaseClient
from src.models.prescriptors import XGBoostPrescriptor
from src.features.feature_engineering import compute_training_features, get_feature_columns

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def strict_chronological_split(df: pd.DataFrame, train_ratio: float = 0.8):
    """
    Strict train/validation split by time with anti-leakage assertion.
    """
    if 'date' in df.columns:
        df = df.sort_values('date').reset_index(drop=True)

    split_idx = max(1, int(len(df) * train_ratio))
    if split_idx >= len(df):
        split_idx = len(df) - 1

    train_df = df.iloc[:split_idx].copy()
    val_df = df.iloc[split_idx:].copy()

    leakage_free = True
    train_end = None
    val_start = None
    if 'date' in df.columns and not val_df.empty:
        train_end = pd.to_datetime(train_df['date']).max()
        val_start = pd.to_datetime(val_df['date']).min()
        leakage_free = bool(train_end < val_start)

    return train_df, val_df, leakage_free, train_end, val_start


def compute_calibration_metrics(y_true, y_pred, train_abs_residuals):
    """
    Regression calibration diagnostics for time-series validation.
    """
    y_true = np.asarray(y_true, dtype=float)
    y_pred = np.asarray(y_pred, dtype=float)
    train_abs_residuals = np.asarray(train_abs_residuals, dtype=float)

    mae = float(mean_absolute_error(y_true, y_pred))
    rmse = float(np.sqrt(mean_squared_error(y_true, y_pred)))
    bias = float(np.mean(y_pred - y_true))

    if y_pred.size >= 2 and np.std(y_pred) > 1e-8:
        slope, intercept = np.polyfit(y_pred, y_true, 1)
    else:
        slope, intercept = 0.0, float(np.mean(y_true))

    q80 = float(np.quantile(train_abs_residuals, 0.80)) if train_abs_residuals.size else 0.0
    q95 = float(np.quantile(train_abs_residuals, 0.95)) if train_abs_residuals.size else 0.0
    abs_err = np.abs(y_true - y_pred)

    return {
        "mae": round(mae, 5),
        "rmse": round(rmse, 5),
        "bias": round(bias, 5),
        "calibration_slope": round(float(slope), 5),
        "calibration_intercept": round(float(intercept), 5),
        "pi80_half_width": round(q80, 5),
        "pi95_half_width": round(q95, 5),
        "pi80_coverage": round(float(np.mean(abs_err <= q80)), 5) if abs_err.size else None,
        "pi95_coverage": round(float(np.mean(abs_err <= q95)), 5) if abs_err.size else None,
    }


def train_for_user(email: str):
    client = DatabaseClient()
    user = client.get_user_by_email(email)
    if not user:
        logger.error(f"User {email} not found.")
        return

    user_dict = dict(user)
    user_id = str(user_dict.get('id'))
    logger.info(f"Training model for User {user_id}...")

    # 1. Fetch daily metrics history
    df = client.get_user_history(user_id)
    if df.empty:
        logger.warning("No data found for user.")
        return

    if len(df) < 14:
        logger.warning(f"Not enough data history to train model (found {len(df)} days, need > 14).")
        if len(df) < 5:
            return

    # 2. Enriched Feature Engineering (27+ features)
    logger.info(f"Computing enriched features on {len(df)} days of data...")
    df = compute_training_features(df)

    # Align input (T) with target (T+1)
    # Target: next-day TSB
    df['target_tsb'] = df['tsb'].shift(-1)
    df = df.dropna(subset=['target_tsb'])

    # Use the enriched feature set
    feature_cols = get_feature_columns()

    # Filter to only columns that exist in the data (handles edge cases)
    available_features = [c for c in feature_cols if c in df.columns]
    missing = set(feature_cols) - set(available_features)
    if missing:
        logger.warning(f"Missing features (will be excluded): {missing}")

    # Drop rows with NaN in feature columns (warmup period from rolling windows)
    df_clean = df.dropna(subset=available_features)
    logger.info(f"Training on {len(df_clean)} samples with {len(available_features)} features")

    if len(df_clean) < 10:
        logger.error(f"Not enough clean data after feature engineering ({len(df_clean)} rows). Need at least 10.")
        return

    train_df, val_df, leakage_free, train_end, val_start = strict_chronological_split(df_clean, train_ratio=0.8)
    if not leakage_free:
        logger.error("Temporal leakage detected in split (train_end >= val_start). Aborting training.")
        return

    X_train = train_df[available_features].to_numpy()
    y_train = train_df['target_tsb'].to_numpy()
    X_val = val_df[available_features].to_numpy()
    y_val = val_df['target_tsb'].to_numpy()

    logger.info(
        "Chronological split ok: train=%d samples, val=%d samples, train_end=%s, val_start=%s",
        len(train_df),
        len(val_df),
        train_end,
        val_start,
    )

    # 3. Train
    prescriptor = XGBoostPrescriptor()
    prescriptor.fit(X_train, y_train)

    y_hat_train = prescriptor.predict(X_train)
    train_abs_residuals = np.abs(y_train - y_hat_train)

    val_metrics = None
    if len(X_val) > 0:
        y_hat_val = prescriptor.predict(X_val)
        val_metrics = compute_calibration_metrics(y_val, y_hat_val, train_abs_residuals)
        logger.info(
            "Validation metrics (chrono): MAE=%.3f RMSE=%.3f slope=%.3f PI80cov=%.3f",
            val_metrics["mae"],
            val_metrics["rmse"],
            val_metrics["calibration_slope"],
            val_metrics["pi80_coverage"],
        )

    # 4. Save
    model_dir = Path("src/models/saved")
    model_dir.mkdir(parents=True, exist_ok=True)
    model_path = model_dir / f"model_{user_id}.json"

    prescriptor.save(str(model_path))
    logger.info(f"Model saved to {model_path}")

    # 5. Save feature list alongside model (for inference consistency)
    feature_list_path = model_dir / f"features_{user_id}.txt"
    feature_list_path.write_text("\n".join(available_features))
    logger.info(f"Feature list saved to {feature_list_path}")

    metrics_payload = {
        "user_id": user_id,
        "leakage_free": leakage_free,
        "train_samples": int(len(train_df)),
        "val_samples": int(len(val_df)),
        "train_end": str(train_end) if train_end is not None else None,
        "val_start": str(val_start) if val_start is not None else None,
        "train_metrics": compute_calibration_metrics(y_train, y_hat_train, train_abs_residuals),
        "val_metrics": val_metrics,
        "feature_count": len(available_features),
    }
    metrics_path = model_dir / f"metrics_{user_id}.json"
    metrics_path.write_text(json.dumps(metrics_payload, indent=2))
    logger.info(f"Validation metrics saved to {metrics_path}")

    # 6. Validation Check
    logger.info("--- Validation ---")
    # Use median values from the training set for a sanity check
    median_features = np.array(df_clean[available_features].median(numeric_only=True)).reshape(1, -1)
    pred = prescriptor.predict(median_features)
    logger.info(f"Prediction on median features -> Next TSB: {pred[0]:.2f}")

    # Feature importance (top 10)
    try:
        importances = prescriptor.model.feature_importances_
        importance_pairs = sorted(zip(available_features, importances), key=lambda x: x[1], reverse=True)
        logger.info("Top 10 feature importances:")
        for feat, imp in importance_pairs[:10]:
            logger.info(f"  {feat:25s} : {imp:.4f}")
    except Exception:
        pass


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Train XGBoost model for a user")
    parser.add_argument("--email", default="test@smartcoach.com")
    args = parser.parse_args()

    train_for_user(args.email)
