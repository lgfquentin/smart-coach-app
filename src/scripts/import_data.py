import os
import sys
import argparse
import logging
import pandas as pd
from pathlib import Path

# Add root to path
sys.path.append(os.getcwd())

from src.database.client import DatabaseClient
from src.features.physiology import PhysiologyEngine
from src.services.activity_processor import process_fit_file, recalculate_pmc

# Setup Logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


def main():
    parser = argparse.ArgumentParser(description="Import directory of .fit files into Smart Coach DB")
    parser.add_argument("data_dir", help="Directory containing .fit files")
    parser.add_argument("--email", help="User email to attach activities to", required=True)
    args = parser.parse_args()

    # Init modules
    client = DatabaseClient()
    physio = PhysiologyEngine()

    # Get User ID
    user = client.get_user_by_email(args.email)
    if not user:
        logger.error(f"User {args.email} not found. Please run init_db.py first.")
        return

    user_id = str(user['id'])
    logger.info(f"Importing for User ID: {user_id}")

    # Scan files
    files = list(Path(args.data_dir).glob("*.fit"))
    logger.info(f"Found {len(files)} .fit files in {args.data_dir}")

    for f in files:
        try:
            process_fit_file(
                file_path=str(f),
                user_id=user_id,
                original_filename=f.name,
                db_client=client,
                physio_engine=physio,
            )
        except Exception as e:
            logger.error(f"Failed to import {f.name}: {e}", exc_info=True)

    # Recalculate PMC
    logger.info("Recalculating PMC (CTL/ATL/TSB)...")
    recalculate_pmc(user_id, client, physio)


if __name__ == "__main__":
    main()
