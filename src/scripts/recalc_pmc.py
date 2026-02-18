import os
import sys
import logging
from pathlib import Path
import pandas as pd

# Add root to path
sys.path.append(os.getcwd())

from src.features.physiology import PhysiologyEngine
from src.database.client import DatabaseClient

# Setup Logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def recalculate_pmc(email: str):
    client = DatabaseClient()
    physio = PhysiologyEngine()
    
    # Get User ID
    user = client.get_user_by_email(email)
    if not user:
        logger.error(f"User {email} not found.")
        return
    
    user_id = str(user['id'])
    logger.info(f"Recalculating PMC for {email} (ID: {user_id})...")
    
    # 1. Fetch Daily Load
    df_daily = client.get_daily_tss(user_id)
    if df_daily.empty:
        logger.warning("No activities found. Cannot calculate PMC.")
        return

    logger.info(f"Found {len(df_daily)} active days.")

    # 2. Reindex to have continuous dates (important for decay)
    full_idx = pd.date_range(start=df_daily.index.min(), end=df_daily.index.max(), freq='D')
    df_daily = df_daily.reindex(full_idx, fill_value=0)
    df_daily.index.name = 'date'
    
    # 3. Calculate PMC
    df_pmc = physio.calculate_pmc(df_daily['day_load'])
    
    # Merge back day_load
    df_final = df_pmc.join(df_daily['day_load'])
    
    # 4. Save
    client.upsert_daily_metrics(user_id, df_final)
    logger.info("PMC successfully updated in daily_metrics table.")

if __name__ == "__main__":
    if len(sys.argv) > 1:
        email = sys.argv[1]
    else:
        email = "test@smartcoach.com"
        
    recalculate_pmc(email)
