"""
Service de traitement des fichiers .fit.
Logique partagée entre l'upload API et le script d'import batch.
"""
import logging
from datetime import datetime
from typing import Optional, Dict

from src.data.loader import FitLoader
from src.features.physiology import PhysiologyEngine
from src.database.client import DatabaseClient

logger = logging.getLogger(__name__)


def get_user_profile(db_client: DatabaseClient, user_id: str) -> Dict:
    """
    Récupère le profil physiologique d'un utilisateur depuis la DB.
    Fallback sur des valeurs par défaut si non trouvé.
    """
    with db_client.get_connection() as conn:
        user = conn.execute(
            "SELECT ftp, hr_max, hr_rest, weight_kg, metadata FROM users WHERE id = %s",
            (user_id,)
        ).fetchone()

    if user:
        profile = {
            'ftp': user['ftp'] or 250,
            'hr_max': user['hr_max'] or 190,
            'hr_rest': user['hr_rest'] or 50,
            'weight_kg': user['weight_kg'] or 70,
            'threshold_speed': 3.5,  # Default ~4'45"/km
        }
        # Merge metadata overrides if present
        if user.get('metadata') and isinstance(user['metadata'], dict):
            profile.update(user['metadata'])
        return profile

    # Fallback defaults
    return {
        'ftp': 250,
        'hr_max': 190,
        'hr_rest': 50,
        'weight_kg': 70,
        'threshold_speed': 3.5,
    }


def process_fit_file(
    file_path: str,
    user_id: str,
    original_filename: str,
    db_client: DatabaseClient,
    physio_engine: PhysiologyEngine,
) -> Optional[str]:
    """
    Traite un fichier .fit unique: parse, calcule les métriques, insère en DB.
    Retourne l'activity_id ou None en cas d'échec.
    """
    loader = FitLoader(file_path)
    meta = loader.get_metadata()

    if not meta or not meta.get('start_time'):
        logger.warning(f"Skipping {original_filename}: No valid metadata/start_time.")
        return None

    df_streams = loader.parse_records()
    if df_streams.empty:
        logger.warning(f"Skipping {original_filename}: No stream data found.")
        return None

    # Fetch real user profile from DB
    user_profile = get_user_profile(db_client, user_id)
    sport = meta.get('sport', 'unknown')

    # Compute physiological metrics
    load = physio_engine.calculate_universal_load(df_streams, sport, user_profile)
    np_val = (
        physio_engine.calculate_normalized_power(df_streams['power'])
        if 'power' in df_streams.columns else None
    )
    avg_hr = int(df_streams['heart_rate'].mean()) if 'heart_rate' in df_streams.columns else None
    max_hr = int(df_streams['heart_rate'].max()) if 'heart_rate' in df_streams.columns else None
    avg_power = int(df_streams['power'].mean()) if 'power' in df_streams.columns else None

    # Compute TRIMP for HR-based sports
    trimp = None
    if sport not in ['cycling', 'virtual_cycling'] and 'heart_rate' in df_streams.columns:
        duration_min = (
            (df_streams['timestamp'].iloc[-1] - df_streams['timestamp'].iloc[0]).total_seconds() / 60
            if 'timestamp' in df_streams.columns and len(df_streams) > 1
            else len(df_streams) / 60
        )
        trimp = physio_engine.calculate_trimp(
            df_streams['heart_rate'], duration_min,
            user_profile['hr_rest'], user_profile['hr_max']
        )

    # Duration
    if 'timestamp' in df_streams.columns and len(df_streams) > 1:
        duration_sec = (df_streams['timestamp'].iloc[-1] - df_streams['timestamp'].iloc[0]).total_seconds()
    else:
        duration_sec = len(df_streams)

    # Distance
    distance = 0
    if 'distance' in df_streams.columns:
        distance = float(df_streams['distance'].max() - df_streams['distance'].min())

    # Build activity record
    activity_data = {
        'user_id': user_id,
        'start_time': meta.get('start_time', datetime.now()),
        'sport': sport,
        'sub_sport': meta.get('sub_sport'),
        'total_time_sec': duration_sec,
        'distance_meters': distance,
        'tss': load,
        'normalized_power': np_val,
        'trimp': trimp,
        'avg_hr': avg_hr,
        'max_hr': max_hr,
        'avg_power': avg_power,
        'total_work_kj': int((avg_power * duration_sec) / 1000) if avg_power else None,
        'calories': meta.get('total_calories'),
        'source_filename': original_filename,
    }

    # Insert into DB
    activity_id = db_client.insert_activity(activity_data)
    db_client.insert_streams(activity_id, user_id, df_streams)

    logger.info(f"Imported {original_filename} -> activity {activity_id} (TSS: {load:.1f})")
    return activity_id


def recalculate_pmc(user_id: str, db_client: DatabaseClient, physio_engine: PhysiologyEngine):
    """
    Recalcule le PMC (CTL/ATL/TSB) complet pour un utilisateur et met à jour daily_metrics.
    """
    import pandas as pd

    df_daily = db_client.get_daily_tss(user_id)
    if df_daily.empty:
        logger.warning(f"No activities found for PMC calculation for user {user_id}.")
        return

    # Fill missing days with 0 (critical for EWMA decay)
    full_idx = pd.date_range(start=df_daily.index.min(), end=df_daily.index.max(), freq='D')
    df_daily = df_daily.reindex(full_idx, fill_value=0)
    df_daily.index.name = 'date'

    # Compute PMC
    df_pmc = physio_engine.calculate_pmc(df_daily['day_load'])

    # Merge to keep day_load column
    df_final = df_pmc.join(df_daily['day_load'])

    # Persist
    db_client.upsert_daily_metrics(user_id, df_final)
    logger.info(f"PMC recalculated for user {user_id} ({len(df_final)} days).")
