import psycopg
from psycopg.rows import dict_row
import os
import logging
import pandas as pd
from contextlib import contextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import json
from typing import Optional

logger = logging.getLogger(__name__)

class DatabaseClient:
    """
    Client pour interagir avec TimescaleDB (via PostgreSQL).
    Gère la connexion et l'insertion optimisée des données (TimeSeries).
    """
    
    def __init__(self, db_url=None):
        # Par défaut, on cherche dans l'environnement, sinon on utilise les valeurs par défaut
        self.db_url = db_url or os.getenv(
            "DATABASE_URL", 
            "postgresql://smartcoach_user:smartcoach_secret@localhost:5432/smartcoach_db"
        )
        self.conn = None

    @contextmanager
    def get_connection(self):
        """Context manager pour obtenir une connexion."""
        conn = psycopg.connect(self.db_url, row_factory=dict_row)
        try:
            yield conn
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Database transaction error: {e}")
            raise
        finally:
            conn.close()

    def init_schema(self, schema_path="src/database/schema.sql"):
        """Exécute le script SQL d'initialisation."""
        if not os.path.exists(schema_path):
            raise FileNotFoundError(f"Schema file not found at {schema_path}")
            
        with open(schema_path, 'r') as f:
            sql_script = f.read()
            
        with self.get_connection() as conn:
            conn.execute(sql_script)
            logger.info("Database schema initialized successfully.")

    def insert_activity(self, activity_data: dict) -> str:
        """
        Insère une activité et retourne son ID.
        """
        query = """
        INSERT INTO activities (
            user_id, start_time, sport, sub_sport, total_time_sec, distance_meters,
            tss, normalized_power, trimp, avg_hr, max_hr, avg_power, total_work_kj, calories,
            source_filename
        ) VALUES (
            %(user_id)s, %(start_time)s, %(sport)s, %(sub_sport)s, %(total_time_sec)s, %(distance_meters)s,
            %(tss)s, %(normalized_power)s, %(trimp)s, %(avg_hr)s, %(max_hr)s, %(avg_power)s, %(total_work_kj)s, %(calories)s,
            %(source_filename)s
        ) RETURNING id;
        """
        with self.get_connection() as conn:
            result = conn.execute(query, activity_data).fetchone()
            return str(result['id'])

    def insert_streams(self, activity_id: str, user_id: str, df_streams: pd.DataFrame):
        """
        Insertion performante des streams (1Hz) via COPY.
        """
        if df_streams.empty:
            return

        # Préparation du DataFrame pour correspondre exactement aux colonnes de la DB
        # On s'assure que les colonnes existent
        df = df_streams.copy()
        df['activity_id'] = activity_id
        df['user_id'] = user_id
        
        # Mapping des colonnes DataFrame -> DB
        # DB: time, activity_id, user_id, heart_rate, power, cadence, speed, altitude, grade, gap_speed
        # DF attendu doit avoir 'timestamp' -> 'time'
        df = df.rename(columns={'timestamp': 'time'})
        
        # Sélection et ordre des colonnes cibles
        target_cols = [
            'time', 'activity_id', 'user_id', 
            'heart_rate', 'power', 'cadence', 'speed', 'altitude', 'slope', 'gap_speed' # slope -> grade in schema?
        ]
        
        # Renaming slope -> grade if needed based on schema
        if 'slope' in df.columns:
            df = df.rename(columns={'slope': 'grade'})
            
        target_cols = [
            'time', 'activity_id', 'user_id', 
            'heart_rate', 'power', 'cadence', 'speed', 'altitude', 'grade', 'gap_speed'
        ]
        
        # Filter columns present in DF
        available_cols = [c for c in target_cols if c in df.columns]
        
        # On remplit les manquantes avec None/NaN
        for col in target_cols:
            if col not in df.columns:
                df[col] = None
        
        # Ensure integer columns are strictly integers (or None)
        int_cols = ['heart_rate', 'power', 'cadence']
        for col in int_cols:
            if col in df.columns:
                # Convert to numeric, coerce errors -> NaN
                df[col] = pd.to_numeric(df[col], errors='coerce')
                # Round to nearest int (in case of 150.5), then to Int64 (nullable int)
                # Int64 allows pd.NA. We then replace pd.NA with None
                df[col] = df[col].round().astype('Int64').replace({pd.NA: None})

        # For remaining columns (floats, strings), replace NaN with None
        df_final = df[target_cols]
        df_final = df_final.astype(object).where(pd.notnull(df_final), None)
        
        # Utilisation de psycopg.cursor.copy
        with self.get_connection() as conn:
            with conn.cursor().copy(f"COPY activity_streams ({', '.join(target_cols)}) FROM STDIN") as copy:
                for record in df_final.itertuples(index=False):
                    copy.write_row(record)
        
        logger.info(f"Inserted {len(df_final)} stream records for activity {activity_id}")

    def get_daily_tss(self, user_id: str) -> pd.DataFrame:
        """
        Récupère la charge quotidienne (somme TSS) pour calculer le PMC.
        """
        query = """
        SELECT date(start_time) as date, SUM(tss) as day_load
        FROM activities 
        WHERE user_id = %s 
        GROUP BY date(start_time)
        ORDER BY date(start_time) ASC;
        """
        with self.get_connection() as conn:
            rows = conn.execute(query, (user_id,)).fetchall()
            
        if not rows:
            return pd.DataFrame()
            
        df = pd.DataFrame(rows)
        # On s'assure que 'date' est datetime
        df['date'] = pd.to_datetime(df['date'])
        df = df.set_index('date')
        return df

    def upsert_daily_metrics(self, user_id: str, df_pmc: pd.DataFrame):
        """
        Sauvegarde les métriques PMC (CTL, ATL, TSB) en base.
        df_pmc doit avoir l'index date et colonnes: CTL, ATL, TSB, day_load
        """
        if df_pmc.empty:
            return

        with self.get_connection() as conn:
            # On utilise executemany pour la perf, ou une boucle simple
            query = """
            INSERT INTO daily_metrics (date, user_id, load_total, ctl, atl, tsb)
            VALUES (%(date)s, %(user_id)s, %(load_total)s, %(ctl)s, %(atl)s, %(tsb)s)
            ON CONFLICT (user_id, date) DO UPDATE SET
                load_total = EXCLUDED.load_total,
                ctl = EXCLUDED.ctl,
                atl = EXCLUDED.atl,
                tsb = EXCLUDED.tsb,
                updated_at = NOW();
            """
            
            data_to_insert = []
            for date_idx, row in df_pmc.iterrows():
                data_to_insert.append({
                    'date': date_idx.date(),
                    'user_id': user_id,
                    'load_total': float(row.get('day_load', 0) or 0), # day_load vient du get_daily_tss merge
                    'ctl': float(row['CTL']),
                    'atl': float(row['ATL']),
                    'tsb': float(row['TSB'])
                })
                
            conn.cursor().executemany(query, data_to_insert)
            
    def get_user_history(self, user_id: str) -> pd.DataFrame:
        """
        Récupère l'historique complet (Metrics + Performance) pour le ML.
        Jointure daily_metrics + info activités.
        """
        # Pour le ML, on a besoin de: CTL, ATL, Load du jour, et la performance (qui est souvent le load lui-même ou le résultat d'une course)
        # Ici on retourne tout daily_metrics
        query = """
        SELECT date, load_total, ctl, atl, tsb
        FROM daily_metrics
        WHERE user_id = %s
        ORDER BY date ASC
        """
        with self.get_connection() as conn:
            rows = conn.execute(query, (user_id,)).fetchall()
        
        return pd.DataFrame(rows)

    def get_activity_history_for_calibration(self, user_id: str, lookback_days: int = 180) -> pd.DataFrame:
        """
        Returns activity-level history for athlete-specific load calibration.
        Uses only historical activities and raw stress signals (TSS/TRIMP).
        """
        query = """
        SELECT start_time, sport, tss, trimp, total_time_sec
        FROM activities
        WHERE user_id = %s
          AND start_time >= NOW() - (%s * INTERVAL '1 day')
        ORDER BY start_time ASC
        """
        with self.get_connection() as conn:
            rows = conn.execute(query, (user_id, int(lookback_days))).fetchall()

        if not rows:
            return pd.DataFrame(columns=['start_time', 'sport', 'tss', 'trimp', 'total_time_sec'])

        return pd.DataFrame(rows)

    def get_user_by_email(self, email):
        with self.get_connection() as conn:
            return conn.execute("SELECT * FROM users WHERE email = %s", (email,)).fetchone()

    def get_user_by_id(self, user_id):
        with self.get_connection() as conn:
            return conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()

    def get_user_strava_tokens(self, user_id: str) -> dict:
        with self.get_connection() as conn:
            row = conn.execute("SELECT metadata FROM users WHERE id = %s", (user_id,)).fetchone()
        if not row:
            return {}

        metadata = row.get('metadata') if hasattr(row, 'get') else None
        if not isinstance(metadata, dict):
            return {}

        tokens = metadata.get('strava_tokens')
        if not isinstance(tokens, dict):
            return {}

        return {
            'access_token': tokens.get('access_token'),
            'refresh_token': tokens.get('refresh_token'),
            'expires_at': tokens.get('expires_at'),
            'scope': tokens.get('scope'),
            'updated_at': tokens.get('updated_at'),
        }

    def set_user_strava_tokens(
        self,
        user_id: str,
        access_token: Optional[str],
        refresh_token: Optional[str],
        expires_at: Optional[int] = None,
        scope: Optional[str] = None,
    ):
        with self.get_connection() as conn:
            row = conn.execute("SELECT metadata FROM users WHERE id = %s", (user_id,)).fetchone()
            metadata = row.get('metadata') if row and hasattr(row, 'get') else None
            if not isinstance(metadata, dict):
                metadata = {}

            strava_tokens = metadata.get('strava_tokens') if isinstance(metadata.get('strava_tokens'), dict) else {}
            if access_token is not None:
                strava_tokens['access_token'] = access_token
            if refresh_token is not None:
                strava_tokens['refresh_token'] = refresh_token
            if expires_at is not None:
                strava_tokens['expires_at'] = int(expires_at)
            if scope is not None:
                strava_tokens['scope'] = scope
            strava_tokens['updated_at'] = datetime.utcnow().isoformat()

            metadata['strava_tokens'] = strava_tokens

            conn.execute(
                "UPDATE users SET metadata = %s WHERE id = %s",
                (json.dumps(metadata), user_id),
            )

    def create_user(self, name, email, ftp, hr_max, hr_rest, weight_kg):
        query = """
        INSERT INTO users (name, email, ftp, hr_max, hr_rest, weight_kg)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
        """
        with self.get_connection() as conn:
            res = conn.execute(query, (name, email, ftp, hr_max, hr_rest, weight_kg)).fetchone()
            return str(res['id'])

    def next_plan_version(self, user_id: str, conn=None) -> int:
        query = """
        SELECT COALESCE(MAX(plan_version), 0) AS max_version
        FROM training_plans
        WHERE user_id = %s
        """
        if conn is not None:
            row = conn.execute(query, (user_id,)).fetchone()
            return int((row or {}).get('max_version', 0) or 0) + 1
        with self.get_connection() as managed_conn:
            row = managed_conn.execute(query, (user_id,)).fetchone()
            return int((row or {}).get('max_version', 0) or 0) + 1

    def claim_replan_slot(self, user_id: str, now_local: datetime, bypass: bool, trigger_winner: str, conn=None) -> dict:
        """
        Cooldown state machine with persistent counters.
        Normal: 1 replan / 24h.
        Bypass: up to 2 replans / 24h.
        Then lock 24h.
        """
        now_ts = now_local.astimezone(ZoneInfo("UTC"))

        def _claim(_conn):
            row = _conn.execute(
                "SELECT * FROM planning_runtime_state WHERE user_id = %s FOR UPDATE",
                (user_id,),
            ).fetchone()

            if not row:
                row = {
                    'user_id': user_id,
                    'window_start': now_ts,
                    'replans_24h': 0,
                    'last_hard_override_at': None,
                    'lock_until': None,
                }
                _conn.execute(
                    """
                    INSERT INTO planning_runtime_state (
                        user_id, window_start, replans_24h, last_hard_override_at,
                        last_replan_at, bypass_count_24h, lock_until, updated_at
                    )
                    VALUES (%s, %s, 0, NULL, NULL, 0, NULL, NOW())
                    """,
                    (user_id, now_ts),
                )

            window_start = row.get('window_start') or now_ts
            replans_24h = int(row.get('replans_24h') or 0)
            bypass_count_24h = int(row.get('bypass_count_24h') or 0)
            lock_until = row.get('lock_until')
            last_hard_override_at = row.get('last_hard_override_at')
            last_replan_at = row.get('last_replan_at')

            if (now_ts - window_start) >= timedelta(hours=24):
                window_start = now_ts
                replans_24h = 0
                bypass_count_24h = 0
                lock_until = None

            if lock_until and now_ts < lock_until and not bypass:
                raise ValueError("replan_locked_until_window_end")

            limit = 2 if bypass else 1
            if replans_24h >= limit:
                lock_until = now_ts + timedelta(hours=24)
                _conn.execute(
                    """
                    UPDATE planning_runtime_state
                    SET window_start = %s,
                        replans_24h = %s,
                        bypass_count_24h = %s,
                        lock_until = %s,
                        updated_at = NOW()
                    WHERE user_id = %s
                    """,
                    (window_start, replans_24h, bypass_count_24h, lock_until, user_id),
                )
                raise ValueError("replan_limit_reached_locked_24h")

            replans_24h += 1
            if bypass:
                bypass_count_24h += 1
            if trigger_winner in {"match_j_minus_1", "knee_red"}:
                last_hard_override_at = now_ts
            last_replan_at = now_ts

            _conn.execute(
                """
                UPDATE planning_runtime_state
                SET window_start = %s,
                    replans_24h = %s,
                    last_hard_override_at = %s,
                    last_replan_at = %s,
                    bypass_count_24h = %s,
                    lock_until = %s,
                    updated_at = NOW()
                WHERE user_id = %s
                """,
                (
                    window_start,
                    replans_24h,
                    last_hard_override_at,
                    last_replan_at,
                    bypass_count_24h,
                    lock_until,
                    user_id,
                ),
            )

            return {
                'window_start': window_start,
                'replans_24h': replans_24h,
                'last_hard_override_at': last_hard_override_at,
                'last_replan_at': last_replan_at,
                'bypass_count_24h': bypass_count_24h,
                'lock_until': lock_until,
            }

        if conn is not None:
            return _claim(conn)
        with self.get_connection() as managed_conn:
            return _claim(managed_conn)

    def get_active_plan_run(self, user_id: str, conn=None):
        query = """
        SELECT * FROM planning_plan_runs
        WHERE user_id = %s AND is_active = TRUE
        ORDER BY created_at DESC
        LIMIT 1
        FOR UPDATE
        """
        if conn is not None:
            return conn.execute(query, (user_id,)).fetchone()
        with self.get_connection() as managed_conn:
            return managed_conn.execute(query, (user_id,)).fetchone()

    def create_plan_run(self, user_id: str, plan_version: int, trigger_winner: str, trigger_priority: int, reason: str, conn):
        query = """
        INSERT INTO planning_plan_runs (user_id, plan_version, trigger_winner, trigger_priority, reason)
        VALUES (%s, %s, %s, %s, %s)
        RETURNING id
        """
        row = conn.execute(query, (user_id, int(plan_version), trigger_winner, int(trigger_priority), reason)).fetchone()
        return str(row['id'])

    def supersede_plan_run(self, old_run_id: str, new_run_id: str, conn):
        conn.execute(
            """
            UPDATE planning_plan_runs
            SET is_active = FALSE, superseded_by = %s
            WHERE id = %s
            """,
            (new_run_id, old_run_id),
        )

    def log_plan_audit(self, user_id: str, plan_version: int, trigger_winner: str, athlete_timezone: str, details: dict, conn=None):
        query = """
        INSERT INTO planning_audit_log (user_id, plan_version, trigger_winner, athlete_timezone, details)
        VALUES (%s, %s, %s, %s, %s)
        """
        if conn is not None:
            conn.execute(
                query,
                (user_id, int(plan_version), trigger_winner, athlete_timezone, json.dumps(details or {})),
            )
            return
        with self.get_connection() as managed_conn:
            managed_conn.execute(
                query,
                (user_id, int(plan_version), trigger_winner, athlete_timezone, json.dumps(details or {})),
            )

    def save_training_plan(
        self,
        user_id: str,
        plan_items: list,
        plan_version: int = 1,
        trigger_winner: Optional[str] = None,
        trigger_priority: int = 0,
        plan_run_id: Optional[str] = None,
        conn=None,
    ):
        """
        Sauvegarde un plan d'entraînement généré (UPSERT par user_id + date).
        plan_items: list of dicts with keys: date, target_load, target_type,
                    workout_name, workout_details, predicted_ctl, predicted_tsb
        """
        import json
        query = """
        INSERT INTO training_plans (
            user_id, date, target_load, target_type, workout_name, workout_details,
            predicted_ctl, predicted_tsb, plan_version, trigger_winner, trigger_priority, plan_run_id, updated_at
        )
        VALUES (
            %(user_id)s, %(date)s, %(target_load)s, %(target_type)s, %(workout_name)s, %(workout_details)s,
            %(predicted_ctl)s, %(predicted_tsb)s, %(plan_version)s, %(trigger_winner)s, %(trigger_priority)s, %(plan_run_id)s, NOW()
        )
        ON CONFLICT (user_id, date) DO UPDATE SET
            target_load = EXCLUDED.target_load,
            target_type = EXCLUDED.target_type,
            workout_name = EXCLUDED.workout_name,
            workout_details = EXCLUDED.workout_details,
            predicted_ctl = EXCLUDED.predicted_ctl,
            predicted_tsb = EXCLUDED.predicted_tsb,
            plan_version = EXCLUDED.plan_version,
            trigger_winner = EXCLUDED.trigger_winner,
            trigger_priority = EXCLUDED.trigger_priority,
            plan_run_id = EXCLUDED.plan_run_id,
            is_completed = FALSE,
            compliance_score = NULL,
            updated_at = NOW();
        """
        def _save(_conn):
            for item in plan_items:
                details_json = json.dumps(item.get('workout_details')) if item.get('workout_details') else None
                _conn.execute(query, {
                    'user_id': user_id,
                    'date': item['date'],
                    'target_load': int(item['target_load']),
                    'target_type': item.get('target_type'),
                    'workout_name': item.get('workout_name'),
                    'workout_details': details_json,
                    'predicted_ctl': item.get('predicted_ctl'),
                    'predicted_tsb': item.get('predicted_tsb'),
                    'plan_version': int(plan_version),
                    'trigger_winner': trigger_winner,
                    'trigger_priority': int(trigger_priority),
                    'plan_run_id': plan_run_id,
                })

        if conn is not None:
            _save(conn)
            return
        with self.get_connection() as managed_conn:
            _save(managed_conn)

    def claim_upload_idempotency(self, user_id: str, idempotency_key: str, source_filename: str) -> str:
        """
        Returns: claimed | duplicate_processing | duplicate_processed
        """
        with self.get_connection() as conn:
            row = conn.execute(
                "SELECT status FROM activity_ingestion_events WHERE user_id = %s AND idempotency_key = %s FOR UPDATE",
                (user_id, idempotency_key),
            ).fetchone()
            if row:
                try:
                    row_map = dict(row)
                    status = row_map.get('status')
                except Exception:
                    status = row[0] if len(row) > 0 else None
                if status == 'processed':
                    return 'duplicate_processed'
                return 'duplicate_processing'

            conn.execute(
                """
                INSERT INTO activity_ingestion_events (user_id, idempotency_key, source_filename, status)
                VALUES (%s, %s, %s, 'processing')
                """,
                (user_id, idempotency_key, source_filename),
            )
            return 'claimed'

    def mark_upload_idempotency(self, user_id: str, idempotency_key: str, status: str, activity_id: Optional[str] = None):
        with self.get_connection() as conn:
            conn.execute(
                """
                UPDATE activity_ingestion_events
                SET status = %s,
                    activity_id = %s,
                    updated_at = NOW()
                WHERE user_id = %s AND idempotency_key = %s
                """,
                (status, activity_id, user_id, idempotency_key),
            )

    def get_user_timezone(self, user_id: str) -> str:
        with self.get_connection() as conn:
            row = conn.execute("SELECT metadata FROM users WHERE id = %s", (user_id,)).fetchone()
        if not row:
            return "Europe/Paris"
        metadata = row.get('metadata') if hasattr(row, 'get') else None
        if isinstance(metadata, dict):
            return str(metadata.get('athlete_timezone') or "Europe/Paris")
        return "Europe/Paris"

    def get_user_focus_sport(self, user_id: str) -> str:
        with self.get_connection() as conn:
            row = conn.execute("SELECT metadata FROM users WHERE id = %s", (user_id,)).fetchone()
        if not row:
            return "running"
        metadata = row.get('metadata') if hasattr(row, 'get') else None
        if isinstance(metadata, dict):
            return str(metadata.get('focus_sport') or "running")
        return "running"

    def get_daily_realized_and_planned(self, user_id: str, day_date):
        with self.get_connection() as conn:
            realized_row = conn.execute(
                "SELECT load_total FROM daily_metrics WHERE user_id = %s AND date = %s",
                (user_id, day_date),
            ).fetchone()
            planned_row = conn.execute(
                "SELECT target_load FROM training_plans WHERE user_id = %s AND date = %s",
                (user_id, day_date),
            ).fetchone()

        realized = float((realized_row.get('load_total') if realized_row and hasattr(realized_row, 'get') else 0.0) or 0.0)
        planned = float((planned_row.get('target_load') if planned_row and hasattr(planned_row, 'get') else 0.0) or 0.0)
        return realized, planned

    def get_fixed_events_window(self, user_id: str, start_date, end_date):
        query = """
        SELECT date, target_type, target_load
        FROM training_plans
        WHERE user_id = %s AND date BETWEEN %s AND %s
          AND target_type IN ('match', 'training')
        ORDER BY date ASC
        """
        with self.get_connection() as conn:
            rows = conn.execute(query, (user_id, start_date, end_date)).fetchall()

        events = []
        for row in rows:
            row_map = dict(row)
            events.append({
                "date": row_map["date"].isoformat(),
                "type": row_map["target_type"],
                "estimated_tss": int(row_map.get("target_load") or 0),
            })
        return events

    def log_monitoring_event(self, user_id: str, event_type: str, severity: str, details: dict):
        with self.get_connection() as conn:
            conn.execute(
                """
                INSERT INTO planning_monitoring_events (user_id, event_type, severity, details)
                VALUES (%s, %s, %s, %s)
                """,
                (user_id, event_type, severity, json.dumps(details or {})),
            )
