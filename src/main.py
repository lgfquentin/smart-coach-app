from fastapi import FastAPI, UploadFile, File, HTTPException, BackgroundTasks, Header, Body
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import shutil
import os
import uuid
import hashlib
import logging
import gzip
import tempfile
import httpx
import zipfile
from typing import List, Optional, Dict, Mapping
from pydantic import BaseModel, Field
from datetime import date, datetime, timedelta
from dotenv import load_dotenv
from urllib.parse import urlencode

# Internal modules
from src.database.client import DatabaseClient
from src.features.compliance import ComplianceMonitor
from src.features.physiology import PhysiologyEngine
from src.features.readiness import ReadinessEngine
from src.features.load_calibration import MechanicalLoadCalibrator
from src.features.planning_policy import (
    TriggerSignals,
    resolve_trigger_priority,
    is_relative_delta,
    business_now,
    build_cooldown_state_payload,
)
from src.services.activity_processor import process_fit_file, recalculate_pmc

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

# Load environment variables once at startup for all endpoints.
load_dotenv()

app = FastAPI(title="Smart Coach API", version="0.2.0")

# --- CORS ---
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Dependency injection (simple singletons) ---
db_client = DatabaseClient()
compliance_monitor = ComplianceMonitor(db_client)
physio_engine = PhysiologyEngine()
readiness_engine = ReadinessEngine()
mechanical_calibrator = MechanicalLoadCalibrator()


# --- Schemas ---
class FixedEvent(BaseModel):
    date: str  # YYYY-MM-DD
    type: str  # 'match' | 'training'
    estimated_tss: int = 100


class PlanRequest(BaseModel):
    user_id: str
    target_date: date
    target_tss: int = 500
    fixed_events: Optional[List[FixedEvent]] = None
    focus_sport: str = "running"
    allow_cross_training_recovery: bool = False
    max_high_intensity_days: int = 2
    min_rest_days: int = 1
    readiness_context: Optional[Dict] = None
    athlete_timezone: str = "Europe/Paris"
    activity_in_progress: bool = False
    knee_pain_score: Optional[float] = None
    knee_cannot_run: bool = False
    replan_context: Optional[Dict] = None


def enforce_hard_constraints(
    plan: List[Dict],
    fixed_event_types: Dict[int, str],
    knee_red: bool,
    trigger_winner: str,
):
    """
    Final hard constraint enforcement pass applied after any replanning.
    """
    match_j_minus_1_indices = sorted(
        idx - 1 for idx, event_type in fixed_event_types.items()
        if event_type == "match" and idx - 1 >= 0
    )

    for idx in match_j_minus_1_indices:
        if idx < len(plan):
            if float(plan[idx].get("day_load_tss", 0.0)) > 25.0:
                plan[idx]["day_load_tss"] = 25.0
                plan[idx].setdefault("safety_flags", []).append("hard_cap_match_j_minus_1")
                plan[idx]["why"] = "Hard invariant applied: J-1 load capped to 25 TSS."

    if knee_red:
        for item in plan:
            if item.get("prescribed_sport") == "running" and float(item.get("day_load_tss", 0.0)) > 0:
                item["prescribed_sport"] = "cycling"
                item["workout"] = "Free Ride"
                item["details"] = None
                item["why"] = "Hard invariant applied: knee red forces zero running sessions."
                item.setdefault("safety_flags", []).append("knee_run_to_bike_conversion")

    for item in plan:
        item["trigger_winner"] = trigger_winner

    return plan


def assert_hard_invariants_before_persist(plan: List[Dict], fixed_event_types: Dict[int, str], knee_red: bool):
    match_j_minus_1_indices = sorted(
        idx - 1 for idx, event_type in fixed_event_types.items()
        if event_type == "match" and idx - 1 >= 0
    )
    for idx in match_j_minus_1_indices:
        if idx < len(plan) and float(plan[idx].get("day_load_tss", 0.0)) > 25.0:
            raise ValueError("invariant_failed_j_minus_1_cap")
    if knee_red:
        for item in plan:
            if item.get("prescribed_sport") == "running" and float(item.get("day_load_tss", 0.0)) > 0:
                raise ValueError("invariant_failed_knee_running_session")


class ComplianceResponse(BaseModel):
    date: date
    status: str
    delta: float
    msg: str


class ActivityValidationRequest(BaseModel):
    user_id: str
    activity_date: date
    realized_session_tss: float
    planned_session_tss: float = 0.0
    readiness_context: Optional[Dict] = None
    knee_pain_score: Optional[float] = None
    knee_cannot_run: bool = False


class StravaSyncMissingFitRequest(BaseModel):
    user_id: str
    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    after: Optional[datetime] = None
    before: Optional[datetime] = None
    per_page: int = Field(default=100, ge=1, le=200)
    max_pages: int = Field(default=20, ge=1, le=200)
    diagnose_export_404: bool = True


class StravaPotentialFitRequest(BaseModel):
    user_id: str
    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    days: int = Field(default=14, ge=1, le=60)
    per_page: int = Field(default=100, ge=1, le=200)
    max_pages: int = Field(default=5, ge=1, le=50)


class RunningStatsResponse(BaseModel):
    user_id: str
    window_days: int
    weekly_weeks: int
    overview: Dict
    best_efforts: Dict
    weekly_distance: List[Dict]
    load_snapshot: Optional[Dict] = None


class StravaCallbackRequest(BaseModel):
    code: str
    scope: Optional[str] = None


def _log_rollback_event(user_id: str, event_type: str, details: Dict):
    logger.error(f"[ROLLBACK-GUARD] {event_type} for user={user_id} details={details}")
    try:
        db_client.log_monitoring_event(user_id, event_type=event_type, severity="high", details=details)
    except Exception:
        logger.error("Failed to persist rollback monitoring event", exc_info=True)


def _extract_filename_from_headers(headers: Mapping[str, str], fallback: str) -> str:
    content_disposition = str(headers.get("content-disposition") or headers.get("Content-Disposition") or "")
    if "filename=" not in content_disposition:
        return fallback
    filename = content_disposition.split("filename=")[-1].strip().strip('"')
    return filename or fallback


def _normalize_fit_payload(raw_bytes: bytes, source_filename: str) -> bytes:
    if source_filename.lower().endswith(".gz"):
        return gzip.decompress(raw_bytes)
    return raw_bytes


def _sanitize_secret(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip().strip('"').strip("'").strip()
    return cleaned or None


def _strava_unauthorized_detail(response: httpx.Response, refresh_attempted: bool, token_refreshed: bool) -> str:
    base = "Invalid or expired Strava access token"
    if refresh_attempted and not token_refreshed:
        base = "Invalid or expired Strava access token. Refresh also failed or STRAVA_REFRESH_TOKEN is missing"

    try:
        body = response.json()
        if isinstance(body, dict):
            message = body.get("message")
            errors = body.get("errors")
            if isinstance(errors, list) and errors:
                first_error = errors[0] if isinstance(errors[0], dict) else None
                if first_error:
                    field = first_error.get("field")
                    code = first_error.get("code")
                    resource = first_error.get("resource")
                    extra = ", ".join([str(x) for x in [resource, field, code] if x])
                    if extra:
                        return f"{base}. Strava says: {message or 'Authorization Error'} ({extra})"
            if message:
                return f"{base}. Strava says: {message}"
    except Exception:
        pass

    return base


def _has_activity_read_scope(scope_value: Optional[str]) -> bool:
    if not scope_value:
        return False
    scopes = {s.strip() for s in str(scope_value).split(",") if s.strip()}
    return "activity:read" in scopes or "activity:read_all" in scopes


async def _refresh_strava_access_token(refresh_token: str) -> Dict[str, Optional[str]]:
    client_id = os.getenv("STRAVA_CLIENT_ID")
    client_secret = os.getenv("STRAVA_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise HTTPException(
            status_code=500,
            detail="Missing STRAVA_CLIENT_ID/STRAVA_CLIENT_SECRET for token refresh",
        )

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            "https://www.strava.com/oauth/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
        )

    if response.status_code != 200:
        raise HTTPException(
            status_code=401,
            detail=f"Strava token refresh failed ({response.status_code})",
        )

    token_data = response.json()
    new_access_token = token_data.get("access_token")
    if not new_access_token:
        raise HTTPException(status_code=502, detail="Strava refresh response missing access_token")

    return {
        "access_token": new_access_token,
        "refresh_token": token_data.get("refresh_token"),
        "expires_at": token_data.get("expires_at"),
    }


def _resolve_strava_tokens(user_id: str, access_token: Optional[str], refresh_token: Optional[str]):
    stored_tokens: Dict = {}
    try:
        stored_tokens = db_client.get_user_strava_tokens(user_id) or {}
    except Exception:
        logger.error("Failed to read Strava tokens from user metadata", exc_info=True)

    resolved_access = (
        _sanitize_secret(access_token)
        or _sanitize_secret(stored_tokens.get("access_token"))
        or _sanitize_secret(os.getenv("STRAVA_ACCESS_TOKEN"))
    )
    resolved_refresh = (
        _sanitize_secret(refresh_token)
        or _sanitize_secret(stored_tokens.get("refresh_token"))
        or _sanitize_secret(os.getenv("STRAVA_REFRESH_TOKEN"))
    )
    return resolved_access, resolved_refresh, stored_tokens


def _post_activity_replan_if_needed(
    user_id: str,
    athlete_timezone: str,
    realized_session_tss: float,
    planned_session_tss: float,
    activity_date: Optional[date] = None,
    readiness_context: Optional[Dict] = None,
    knee_pain_score: Optional[float] = None,
    knee_cannot_run: bool = False,
):
    now_local = business_now(athlete_timezone)
    day_date = activity_date or now_local.date()

    realized_day_tss, planned_day_tss = db_client.get_daily_realized_and_planned(user_id, day_date)

    standard_day_delta = is_relative_delta(realized_day_tss, planned_day_tss, 0.20)
    critical_day_delta = is_relative_delta(realized_day_tss, planned_day_tss, 0.35)
    critical_session_delta = is_relative_delta(realized_session_tss, planned_session_tss, 0.35)

    knee_pain = float(knee_pain_score if knee_pain_score is not None else (readiness_context or {}).get("pain_score") or 0.0)
    knee_red = bool(knee_cannot_run or knee_pain >= 3.0)

    fixed_events = db_client.get_fixed_events_window(
        user_id,
        start_date=day_date + timedelta(days=1),
        end_date=day_date + timedelta(days=7),
    )
    match_j_minus_1 = any((date.fromisoformat(ev["date"]) - (day_date + timedelta(days=1))).days == 0 and ev.get("type") == "match" for ev in fixed_events)

    decision = resolve_trigger_priority(
        TriggerSignals(
            match_j_minus_1=match_j_minus_1,
            knee_red=knee_red,
            critical_load_delta=critical_day_delta or critical_session_delta,
            standard_load_delta=standard_day_delta,
        )
    )

    # Track rollback guard thresholds in monitoring stream.
    if planned_day_tss > 0 and critical_day_delta:
        _log_rollback_event(
            user_id,
            "critical_daily_delta",
            {
                "realized_day_tss": realized_day_tss,
                "planned_day_tss": planned_day_tss,
                "athlete_timezone": athlete_timezone,
            },
        )

    should_replan = decision.winner in {
        "match_j_minus_1",
        "knee_red",
        "critical_load_delta",
        "standard_load_delta",
    }
    if not should_replan:
        return {
            "replanned": False,
            "reason": "no_threshold_exceeded",
            "trigger_winner": decision.winner,
            "realized_day_tss": realized_day_tss,
            "planned_day_tss": planned_day_tss,
        }

    payload = PlanRequest(
        user_id=user_id,
        target_date=day_date,
        fixed_events=[FixedEvent(**ev) for ev in fixed_events],
        focus_sport=db_client.get_user_focus_sport(user_id),
        readiness_context=readiness_context,
        athlete_timezone=athlete_timezone,
        activity_in_progress=False,
        knee_pain_score=knee_pain,
        knee_cannot_run=knee_cannot_run,
        replan_context={
            "realized_day_tss": realized_day_tss,
            "planned_day_tss": planned_day_tss,
            "realized_session_tss": float(realized_session_tss),
            "planned_session_tss": float(planned_session_tss),
        },
    )

    result = generate_plan_endpoint(payload)
    return {
        "replanned": True,
        "trigger_winner": result.get("trigger_winner", decision.winner),
        "reason": decision.reason,
        "realized_day_tss": realized_day_tss,
        "planned_day_tss": planned_day_tss,
        "schedule_count": len(result.get("schedule", [])),
    }


# --- Background Task ---
def process_upload_task(file_path: str, user_id: str, original_filename: str, idempotency_key: str):
    """Background task: process .fit file upload."""
    logger.info(f"Processing upload {original_filename} for user {user_id}")
    try:
        activity_id = process_fit_file(
            file_path=file_path,
            user_id=user_id,
            original_filename=original_filename,
            db_client=db_client,
            physio_engine=physio_engine,
        )

        if not activity_id:
            logger.warning(f"Upload processing returned no activity for {original_filename}")
            db_client.mark_upload_idempotency(user_id, idempotency_key, status="failed")
            return

        db_client.mark_upload_idempotency(user_id, idempotency_key, status="processed", activity_id=activity_id)

        # Recalculate PMC after new activity
        recalculate_pmc(user_id, db_client, physio_engine)

        athlete_timezone = db_client.get_user_timezone(user_id)
        with db_client.get_connection() as conn:
            row = conn.execute("SELECT tss FROM activities WHERE id = %s", (activity_id,)).fetchone()
        if row:
            try:
                row_map = dict(row)
                realized_session_tss = float(row_map.get("tss") or 0.0)
            except Exception:
                realized_session_tss = float(row[0] or 0.0)
        else:
            realized_session_tss = 0.0
        _, planned_day_tss = db_client.get_daily_realized_and_planned(user_id, business_now(athlete_timezone).date())

        try:
            replan_result = _post_activity_replan_if_needed(
                user_id=user_id,
                athlete_timezone=athlete_timezone,
                realized_session_tss=realized_session_tss,
                planned_session_tss=planned_day_tss,
                activity_date=business_now(athlete_timezone).date(),
                readiness_context=None,
            )
            logger.info(f"Post-upload replan result for {user_id}: {replan_result}")
        except Exception as replan_exc:
            logger.error(f"Post-upload replan failed: {replan_exc}", exc_info=True)
            _log_rollback_event(user_id, "post_upload_replan_failed", {"error": str(replan_exc)})

        # Check Compliance post-upload
        activity_date = business_now(athlete_timezone).date()
        try:
            status = compliance_monitor.check_compliance(user_id, activity_date)
            if status.get('action_required'):
                logger.warning(f"Compliance Alert for {user_id}: deviation detected on {activity_date}.")
                # In V2: trigger re-planning via message queue (Celery/RabbitMQ)
        except Exception as e:
            logger.error(f"Compliance check failed: {e}")

    except Exception as e:
        logger.error(f"Error processing upload: {e}", exc_info=True)
        try:
            db_client.mark_upload_idempotency(user_id, idempotency_key, status="failed")
        except Exception:
            logger.error("Failed to update upload idempotency state", exc_info=True)
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)


# --- Endpoints ---

@app.get("/")
def health_check():
    return {"status": "ok", "service": "Smart Coach API", "version": "0.2.0"}


@app.post("/activities/upload")
async def upload_activity(
    background_tasks: BackgroundTasks,
    user_id: str,
    file: UploadFile = File(...),
    x_idempotency_key: Optional[str] = Header(default=None),
):
    """Upload d'un fichier .fit. Le traitement est asynchrone."""
    if not file.filename or not file.filename.endswith('.fit'):
        raise HTTPException(status_code=400, detail="Only .fit files are supported")

    # Save temp file
    temp_filename = f"temp_{uuid.uuid4()}.fit"
    hasher = hashlib.sha256()
    with open(temp_filename, "wb") as buffer:
        while True:
            chunk = file.file.read(1024 * 1024)
            if not chunk:
                break
            buffer.write(chunk)
            hasher.update(chunk)

    idempotency_key = x_idempotency_key or hasher.hexdigest()
    claim = db_client.claim_upload_idempotency(user_id, idempotency_key, file.filename)
    if claim == "duplicate_processed":
        if os.path.exists(temp_filename):
            os.remove(temp_filename)
        return {"message": "Duplicate upload ignored (already processed).", "idempotency_key": idempotency_key}
    if claim == "duplicate_processing":
        if os.path.exists(temp_filename):
            os.remove(temp_filename)
        return JSONResponse(
            status_code=202,
            content={"message": "Upload already processing.", "idempotency_key": idempotency_key},
        )

    # Queue processing
    background_tasks.add_task(process_upload_task, temp_filename, user_id, file.filename, idempotency_key)

    return {"message": "File received. Processing started in background.", "idempotency_key": idempotency_key}


@app.post("/activities/upload-zip")
async def upload_activities_zip(
    user_id: str,
    file: UploadFile = File(...),
):
    """
    Batch upload: importe tous les .fit (et .fit.gz) contenus dans une archive .zip.
    Les doublons sont évités via idempotency key basée sur le hash du contenu FIT normalisé.
    """
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Only .zip files are supported")

    zip_temp_path = None
    work_dir = None

    scanned = 0
    imported = 0
    duplicate_processed = 0
    duplicate_processing = 0
    failed = 0

    try:
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".zip", delete=False) as tmp_zip:
            zip_temp_path = tmp_zip.name
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                tmp_zip.write(chunk)

        work_dir = tempfile.mkdtemp(prefix="fit_zip_import_")

        with zipfile.ZipFile(zip_temp_path, "r") as archive:
            fit_members = [
                info for info in archive.infolist()
                if not info.is_dir() and info.filename.lower().endswith((".fit", ".fit.gz"))
            ]

            if not fit_members:
                raise HTTPException(status_code=400, detail="Zip does not contain any .fit or .fit.gz files")

            for info in fit_members:
                scanned += 1
                source_filename = os.path.basename(info.filename) or f"fit_{scanned}.fit"
                try:
                    raw_bytes = archive.read(info)
                    normalized_fit_bytes = _normalize_fit_payload(raw_bytes, source_filename)
                    if not normalized_fit_bytes:
                        failed += 1
                        continue

                    hash_key = hashlib.sha256(normalized_fit_bytes).hexdigest()
                    idempotency_key = f"zip_fit_{hash_key}"

                    claim = db_client.claim_upload_idempotency(user_id, idempotency_key, source_filename)
                    if claim == "duplicate_processed":
                        duplicate_processed += 1
                        continue
                    if claim == "duplicate_processing":
                        duplicate_processing += 1
                        continue

                    fit_path = os.path.join(work_dir, f"{uuid.uuid4()}.fit")
                    with open(fit_path, "wb") as out_fit:
                        out_fit.write(normalized_fit_bytes)

                    activity_id = process_fit_file(
                        file_path=fit_path,
                        user_id=user_id,
                        original_filename=source_filename,
                        db_client=db_client,
                        physio_engine=physio_engine,
                    )
                    if not activity_id:
                        db_client.mark_upload_idempotency(user_id, idempotency_key, status="failed", activity_id=None)
                        failed += 1
                        continue

                    db_client.mark_upload_idempotency(
                        user_id,
                        idempotency_key,
                        status="processed",
                        activity_id=activity_id,
                    )
                    imported += 1
                except HTTPException:
                    raise
                except Exception:
                    failed += 1
                    logger.error("ZIP FIT import failed for member %s", info.filename, exc_info=True)

        if imported > 0:
            recalculate_pmc(user_id, db_client, physio_engine)

        return {
            "message": "Zip FIT import completed",
            "user_id": user_id,
            "scanned": scanned,
            "imported": imported,
            "duplicate_processed": duplicate_processed,
            "duplicate_processing": duplicate_processing,
            "failed": failed,
        }
    finally:
        if zip_temp_path and os.path.exists(zip_temp_path):
            os.remove(zip_temp_path)
        if work_dir and os.path.isdir(work_dir):
            shutil.rmtree(work_dir, ignore_errors=True)


@app.post("/activities/validate")
def validate_activity_and_replan(request: ActivityValidationRequest):
    """
    Manual validation endpoint when no FIT upload is available.
    Uses the same post-activity replan decision path.
    """
    athlete_timezone = db_client.get_user_timezone(request.user_id)

    # Persist/update day load proxy in daily_metrics when user validates manually.
    with db_client.get_connection() as conn:
        conn.execute(
            """
            INSERT INTO daily_metrics (date, user_id, load_total, ctl, atl, tsb)
            VALUES (%s, %s, %s, 0, 0, 0)
            ON CONFLICT (user_id, date) DO UPDATE SET
                load_total = EXCLUDED.load_total,
                updated_at = NOW()
            """,
            (request.activity_date, request.user_id, float(request.realized_session_tss)),
        )

    result = _post_activity_replan_if_needed(
        user_id=request.user_id,
        athlete_timezone=athlete_timezone,
        realized_session_tss=float(request.realized_session_tss),
        planned_session_tss=float(request.planned_session_tss),
        activity_date=request.activity_date,
        readiness_context=request.readiness_context,
        knee_pain_score=request.knee_pain_score,
        knee_cannot_run=request.knee_cannot_run,
    )
    return result


@app.get("/users/{user_id}/compliance/{date_str}")
def get_compliance(user_id: str, date_str: str):
    """Récupère le statut de conformité pour une date donnée."""
    try:
        target_date = date.fromisoformat(date_str)
        status = compliance_monitor.check_compliance(user_id, target_date)
        return status
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format. Use YYYY-MM-DD")


@app.get("/users/{user_id}/history")
def get_user_history_endpoint(user_id: str):
    """Récupère l'historique complet (PMC) pour les graphiques."""
    df = db_client.get_user_history(user_id)
    if df.empty:
        return []

    result = df.reset_index().to_dict(orient='records')
    for r in result:
        if isinstance(r.get('date'), (date, datetime)):
            r['date'] = r['date'].isoformat()
    return result


@app.get("/users/{user_id}/running-stats", response_model=RunningStatsResponse)
def get_running_stats_endpoint(user_id: str, window_days: int = 42, weekly_weeks: int = 8):
    """
    Running analytics snapshot for dashboard tabs (Garmin/Strava/Coros-like KPIs).
    """
    if window_days < 7 or window_days > 365:
        raise HTTPException(status_code=400, detail="window_days must be between 7 and 365")
    if weekly_weeks < 4 or weekly_weeks > 52:
        raise HTTPException(status_code=400, detail="weekly_weeks must be between 4 and 52")

    running_clause = "LOWER(COALESCE(sport, '')) IN ('running', 'run')"

    with db_client.get_connection() as conn:
        aggregate_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS sessions,
                COALESCE(SUM(distance_meters), 0) AS total_distance_m,
                COALESCE(SUM(total_time_sec), 0) AS total_time_sec,
                COALESCE(SUM(tss), 0) AS total_tss,
                AVG(avg_hr) AS avg_hr,
                MAX(max_hr) AS max_hr,
                MAX(distance_meters) AS longest_run_m
            FROM activities
            WHERE user_id = %s
              AND start_time >= NOW() - (%s * INTERVAL '1 day')
              AND {running_clause}
              AND total_time_sec > 0
              AND distance_meters > 0
            """,
            (user_id, window_days),
        ).fetchone()

        weekly_rows = conn.execute(
            f"""
            SELECT
                DATE_TRUNC('week', start_time)::date AS week_start,
                COUNT(*) AS sessions,
                COALESCE(SUM(distance_meters), 0) AS distance_m
            FROM activities
            WHERE user_id = %s
              AND start_time >= NOW() - (%s * INTERVAL '1 day')
              AND {running_clause}
              AND total_time_sec > 0
              AND distance_meters > 0
            GROUP BY 1
            ORDER BY week_start ASC
            """,
            (user_id, weekly_weeks * 7),
        ).fetchall()

        effort_rows = conn.execute(
            f"""
            SELECT id, start_time, distance_meters, total_time_sec
            FROM activities
            WHERE user_id = %s
              AND start_time >= NOW() - (%s * INTERVAL '1 day')
              AND {running_clause}
              AND total_time_sec > 0
              AND distance_meters > 0
            ORDER BY start_time DESC
            """,
            (user_id, window_days),
        ).fetchall()

        longest_row = conn.execute(
            f"""
            SELECT start_time, distance_meters
            FROM activities
            WHERE user_id = %s
              AND start_time >= NOW() - (%s * INTERVAL '1 day')
              AND {running_clause}
              AND total_time_sec > 0
              AND distance_meters > 0
            ORDER BY distance_meters DESC, start_time DESC
            LIMIT 1
            """,
            (user_id, window_days),
        ).fetchone()

        load_row = conn.execute(
            """
            SELECT date, ctl, atl, tsb
            FROM daily_metrics
            WHERE user_id = %s
            ORDER BY date DESC
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()

    aggregate = dict(aggregate_row) if aggregate_row else {}
    sessions = int(aggregate.get("sessions") or 0)
    total_distance_m = float(aggregate.get("total_distance_m") or 0.0)
    total_time_sec = float(aggregate.get("total_time_sec") or 0.0)
    total_tss = float(aggregate.get("total_tss") or 0.0)

    avg_pace_min_per_km = None
    if total_distance_m > 0 and total_time_sec > 0:
        avg_pace_min_per_km = (total_time_sec / (total_distance_m / 1000.0)) / 60.0

    best_effort_targets = {
        "5k": 5000.0,
        "10k": 10000.0,
        "half_marathon": 21097.5,
    }
    best_efforts: Dict[str, Optional[Dict[str, object]]] = {
        "5k": None,
        "10k": None,
        "half_marathon": None,
    }

    for row in effort_rows:
        activity = dict(row)
        distance = float(activity.get("distance_meters") or 0.0)
        duration = float(activity.get("total_time_sec") or 0.0)
        if distance <= 0 or duration <= 0:
            continue
        pace_sec_per_meter = duration / distance
        for key, target_m in best_effort_targets.items():
            if distance < target_m:
                continue
            equivalent_time_sec = pace_sec_per_meter * target_m
            current = best_efforts.get(key)
            current_equivalent = None
            if isinstance(current, dict):
                try:
                    raw_equivalent = current.get("equivalent_time_sec")
                    if raw_equivalent is not None:
                        current_equivalent = float(str(raw_equivalent))
                except Exception:
                    current_equivalent = None
            if current_equivalent is None or equivalent_time_sec < current_equivalent:
                start_time = activity.get("start_time")
                best_efforts[key] = {
                    "equivalent_time_sec": round(equivalent_time_sec, 1),
                    "source_activity_id": str(activity.get("id")),
                    "source_date": start_time.isoformat() if isinstance(start_time, (datetime, date)) else None,
                }

    weekly_distance = []
    for row in weekly_rows:
        week = dict(row)
        week_start = week.get("week_start")
        weekly_distance.append(
            {
                "week_start": week_start.isoformat() if isinstance(week_start, (datetime, date)) else str(week_start),
                "distance_km": round(float(week.get("distance_m") or 0.0) / 1000.0, 2),
                "sessions": int(week.get("sessions") or 0),
            }
        )

    longest_run_date = None
    if longest_row:
        longest_map = dict(longest_row)
        longest_start = longest_map.get("start_time")
        if isinstance(longest_start, (datetime, date)):
            longest_run_date = longest_start.isoformat()

    load_snapshot = None
    if load_row:
        load_map = dict(load_row)
        snapshot_date = load_map.get("date")
        load_snapshot = {
            "date": snapshot_date.isoformat() if isinstance(snapshot_date, (datetime, date)) else str(snapshot_date),
            "ctl": float(load_map.get("ctl") or 0.0),
            "atl": float(load_map.get("atl") or 0.0),
            "tsb": float(load_map.get("tsb") or 0.0),
        }

    return {
        "user_id": user_id,
        "window_days": window_days,
        "weekly_weeks": weekly_weeks,
        "overview": {
            "sessions": sessions,
            "total_distance_km": round(total_distance_m / 1000.0, 2),
            "total_duration_hours": round(total_time_sec / 3600.0, 2),
            "total_tss": round(total_tss, 1),
            "avg_session_distance_km": round((total_distance_m / 1000.0) / sessions, 2) if sessions > 0 else 0.0,
            "avg_pace_min_per_km": round(avg_pace_min_per_km, 2) if avg_pace_min_per_km is not None else None,
            "avg_hr": round(float(aggregate.get("avg_hr") or 0.0), 1) if aggregate.get("avg_hr") is not None else None,
            "max_hr": int(aggregate.get("max_hr") or 0) if aggregate.get("max_hr") is not None else None,
            "longest_run_km": round(float(aggregate.get("longest_run_m") or 0.0) / 1000.0, 2),
            "longest_run_date": longest_run_date,
        },
        "best_efforts": best_efforts,
        "weekly_distance": weekly_distance,
        "load_snapshot": load_snapshot,
    }


@app.post("/planning/generate")
def generate_plan_endpoint(request: PlanRequest):
    """
    Génère un plan d'entraînement optimisé via:
    1. Chargement du modèle XGBoost entraîné (si disponible)
    2. Optimisation via Algorithme Génétique (GA) avec contraintes physiologiques
    3. Traduction TSS -> séances concrètes via WorkoutSelector
    4. Sauvegarde en base (training_plans)
    """
    try:
        now_local = business_now(request.athlete_timezone)

        if request.activity_in_progress:
            _log_rollback_event(
                request.user_id,
                "replan_during_activity_blocked",
                {"athlete_timezone": request.athlete_timezone},
            )
            raise HTTPException(status_code=409, detail="Invariant: replan is forbidden while activity is in progress")

        if request.focus_sport not in {"running", "cycling", "football"}:
            raise HTTPException(status_code=400, detail="focus_sport must be one of: running, cycling, football")

        if request.max_high_intensity_days < 0 or request.max_high_intensity_days > 7:
            raise HTTPException(status_code=400, detail="max_high_intensity_days must be between 0 and 7")

        if request.min_rest_days < 0 or request.min_rest_days > 7:
            raise HTTPException(status_code=400, detail="min_rest_days must be between 0 and 7")

        if request.max_high_intensity_days + request.min_rest_days > 7:
            raise HTTPException(
                status_code=400,
                detail="max_high_intensity_days + min_rest_days cannot exceed 7 for a 7-day plan",
            )

        # --- 1. Fetch current physiological state ---
        df_history = db_client.get_user_history(request.user_id)

        if df_history.empty:
            logger.warning(f"No history for user {request.user_id}, using Cold Start defaults.")
            current_ctl = 0.0
            current_atl = 0.0
        else:
            last_record = df_history.iloc[-1]
            current_ctl = float(last_record['ctl'])
            current_atl = float(last_record['atl'])

        # --- 2. Load trained XGBoost model (if available) ---
        from src.models.prescriptors import GeneticPlanner, XGBoostPrescriptor

        xgb_model = XGBoostPrescriptor()
        model_path = f"src/models/saved/model_{request.user_id}.json"

        if os.path.exists(model_path):
            try:
                xgb_model.load(model_path)
                logger.info(f"Loaded trained XGBoost model for {request.user_id}")
            except Exception as e:
                logger.error(f"Failed to load model: {e}. Falling back to Banister-only.")
                xgb_model = None
        else:
            logger.info(f"No trained model for {request.user_id}. Using Banister-only mode.")
            xgb_model = None

        # --- 3. Parse fixed events ---
        fixed_events = {}
        fixed_event_types = {}
        fixed_events_by_date = {}
        plan_start = now_local.date() + timedelta(days=1)  # Plan starts tomorrow in athlete timezone

        if request.fixed_events:
            for ev in request.fixed_events:
                try:
                    ev_date = date.fromisoformat(ev.date)
                    day_index = (ev_date - plan_start).days
                    if 0 <= day_index < 7:
                        fixed_events[day_index] = ev.estimated_tss
                        fixed_event_types[day_index] = ev.type
                        fixed_events_by_date[ev_date] = ev
                except ValueError:
                    logger.warning(f"Invalid date in fixed_events: {ev.date}")

        realized_day_tss = 0.0
        planned_day_tss = 0.0
        realized_session_tss = 0.0
        planned_session_tss = 0.0
        if request.replan_context:
            realized_day_tss = float(request.replan_context.get("realized_day_tss", 0.0) or 0.0)
            planned_day_tss = float(request.replan_context.get("planned_day_tss", 0.0) or 0.0)
            realized_session_tss = float(request.replan_context.get("realized_session_tss", 0.0) or 0.0)
            planned_session_tss = float(request.replan_context.get("planned_session_tss", 0.0) or 0.0)

        standard_day_delta = is_relative_delta(realized_day_tss, planned_day_tss, 0.20)
        critical_day_delta = is_relative_delta(realized_day_tss, planned_day_tss, 0.35)
        critical_session_delta = is_relative_delta(realized_session_tss, planned_session_tss, 0.35)

        knee_pain = float(request.knee_pain_score if request.knee_pain_score is not None else (request.readiness_context or {}).get("pain_score") or 0.0)
        knee_red = bool(request.knee_cannot_run or knee_pain >= 3.0)
        match_j_minus_1 = any(day_index == 0 and event_type == "match" for day_index, event_type in fixed_event_types.items())

        trigger_decision = resolve_trigger_priority(
            TriggerSignals(
                match_j_minus_1=match_j_minus_1,
                knee_red=knee_red,
                critical_load_delta=critical_day_delta or critical_session_delta,
                standard_load_delta=standard_day_delta,
            )
        )

        # --- 4. Run Genetic Algorithm ---
        calibration_history = db_client.get_activity_history_for_calibration(request.user_id, lookback_days=180)
        calibration_result = mechanical_calibrator.calibrate(
            calibration_history,
            sport=request.focus_sport,
            as_of_date=plan_start,
        )

        planner = GeneticPlanner(
            current_ctl=current_ctl,
            current_atl=current_atl,
            xgb_model=xgb_model,
            fixed_events=fixed_events,
            fixed_event_types=fixed_event_types,
            sport=request.focus_sport,
            allow_cross_training_recovery=request.allow_cross_training_recovery,
            max_high_intensity_days=request.max_high_intensity_days,
            min_rest_days=request.min_rest_days,
            knee_pain_score=knee_pain,
            knee_red=knee_red,
            trigger_winner=trigger_decision.winner,
        )
        planner.mechanical_factor = calibration_result.mechanical_factor
        planner.mechanical_confidence = calibration_result.confidence
        planner.mechanical_uncertainty = calibration_result.uncertainty
        planner.mechanical_bounds = (calibration_result.lower_bound, calibration_result.upper_bound)
        planner.mechanical_conservative_mode = calibration_result.conservative_mode
        planner.mechanical_calibration_flags = calibration_result.flags

        readiness_assessment = None
        if request.readiness_context:
            readiness_assessment = readiness_engine.assess(
                hrv_rmssd=request.readiness_context.get("hrv_rmssd"),
                sleep_hours=request.readiness_context.get("sleep_hours"),
                srpe_fatigue=request.readiness_context.get("srpe_fatigue"),
                pain_score=request.readiness_context.get("pain_score"),
                hrv_history=request.readiness_context.get("hrv_history"),
                sleep_history=request.readiness_context.get("sleep_history"),
                srpe_history=request.readiness_context.get("srpe_history"),
                pain_history=request.readiness_context.get("pain_history"),
                recent_negative_counts=request.readiness_context.get("recent_negative_counts"),
                hours_since_last_hard_override=request.readiness_context.get("hours_since_last_hard_override"),
            )

            planner.readiness_score = readiness_assessment.score
            planner.readiness_level = readiness_assessment.level
            planner.readiness_flags = readiness_assessment.flags
            planner.readiness_data_quality = readiness_assessment.data_quality_score
            planner.readiness_hard_override_allowed = readiness_assessment.hard_override_allowed
            planner.readiness_cooldown_active = readiness_assessment.cooldown_active
            planner.readiness_negative_signals_count = readiness_assessment.negative_signals_count
            planner.readiness_hysteresis_streak_days = readiness_assessment.hysteresis_streak_days

        plan = planner.generate_plan(days=7)
        plan = enforce_hard_constraints(
            plan,
            fixed_event_types=fixed_event_types,
            knee_red=knee_red,
            trigger_winner=trigger_decision.winner,
        )
        assert_hard_invariants_before_persist(plan, fixed_event_types, knee_red)

        cooldown_payload = {"replans_24h": 0, "lock_until": None, "window_start": None, "last_hard_override_at": None}
        lock_state = {"is_locked": False, "lock_until": None}

        for item in plan:
            item["trigger_winner"] = trigger_decision.winner
            item["trigger_reason"] = trigger_decision.reason
            item["trigger_priority"] = trigger_decision.priority_score
            item["cooldown_state"] = cooldown_payload
            item["lock_state"] = lock_state
            item.setdefault("why", "No explanation provided.")
            item.setdefault("amber_reduction_pct", 0.0)
            item.setdefault("safety_flags", [])

        # --- 5. Attach dates and save to DB ---
        plan_items_for_db = []
        for item in plan:
            item_date = plan_start + timedelta(days=item['day_index'])
            item['date'] = item_date.isoformat()

            plan_items_for_db.append({
                'date': item_date,
                'target_load': item['day_load_tss'],
                'target_type': item['target_type'],
                'workout_name': item['workout'],
                'workout_details': item.get('details'),
                'predicted_ctl': item['predicted_ctl'],
                'predicted_tsb': item['predicted_tsb'],
            })

        # Save plan to DB with transactional cooldown + priority-based supersede.
        try:
            with db_client.get_connection() as conn:
                bypass_reason = trigger_decision.winner in {"match_j_minus_1", "knee_red"}
                cooldown_state = db_client.claim_replan_slot(
                    request.user_id,
                    now_local,
                    bypass=bypass_reason,
                    trigger_winner=trigger_decision.winner,
                    conn=conn,
                )
                if cooldown_state.get("replans_24h", 0) > 2 and not bypass_reason:
                    _log_rollback_event(
                        request.user_id,
                        "replan_count_above_two_normal_mode",
                        {"replans_24h": cooldown_state.get("replans_24h", 0)},
                    )

                active_run = db_client.get_active_plan_run(request.user_id, conn=conn)
                active_run_map = dict(active_run) if active_run else None
                active_priority = int(active_run_map.get("trigger_priority", -1) or -1) if active_run_map else -1
                can_supersede = (
                    active_run_map is None
                    or trigger_decision.priority_score > active_priority
                    or trigger_decision.priority_score == active_priority
                )
                if not can_supersede:
                    raise HTTPException(status_code=409, detail="incoming_plan_priority_lower_than_active")

                plan_version = db_client.next_plan_version(request.user_id, conn=conn)
                new_run_id = db_client.create_plan_run(
                    user_id=request.user_id,
                    plan_version=plan_version,
                    trigger_winner=trigger_decision.winner,
                    trigger_priority=trigger_decision.priority_score,
                    reason=trigger_decision.reason,
                    conn=conn,
                )
                if active_run_map:
                    db_client.supersede_plan_run(str(active_run_map["id"]), new_run_id, conn=conn)

                db_client.save_training_plan(
                    request.user_id,
                    plan_items_for_db,
                    plan_version=plan_version,
                    trigger_winner=trigger_decision.winner,
                    trigger_priority=trigger_decision.priority_score,
                    plan_run_id=new_run_id,
                    conn=conn,
                )
                db_client.log_plan_audit(
                    user_id=request.user_id,
                    plan_version=plan_version,
                    trigger_winner=trigger_decision.winner,
                    athlete_timezone=request.athlete_timezone,
                    details={
                        "trigger_reason": trigger_decision.reason,
                        "trigger_priority": trigger_decision.priority_score,
                        "knee_pain_score": knee_pain,
                        "knee_red": knee_red,
                        "critical_day_delta": critical_day_delta,
                        "standard_day_delta": standard_day_delta,
                        "critical_session_delta": critical_session_delta,
                        "match_j_minus_1": match_j_minus_1,
                        "plan_run_id": new_run_id,
                    },
                    conn=conn,
                )

            cooldown_payload = build_cooldown_state_payload(cooldown_state)
            lock_until = cooldown_state.get("lock_until")
            now_utc = now_local.astimezone(tz=lock_until.tzinfo) if lock_until is not None else now_local
            lock_state = {
                "is_locked": bool(lock_until is not None and now_utc < lock_until),
                "lock_until": cooldown_payload.get("lock_until"),
            }

            for item in plan:
                item["cooldown_state"] = cooldown_payload
                item["lock_state"] = lock_state

            logger.info(f"Plan saved to DB for user {request.user_id}")
        except ValueError as e:
            if str(e).startswith("invariant_failed_"):
                logger.error(f"Invariant violation, rejecting persist: {e}")
                _log_rollback_event(request.user_id, str(e), {"phase": "persist_guard"})
                raise HTTPException(status_code=409, detail=str(e))
            if str(e).startswith("replan_"):
                _log_rollback_event(request.user_id, str(e), {"phase": "cooldown"})
                raise HTTPException(status_code=429, detail=str(e))
            logger.error(f"Failed to save plan to DB: {e}")
            raise
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to save plan to DB: {e}")
            raise

        # --- 6. XGBoost prediction comparison (if model available) ---
        xgb_forecast = None
        if xgb_model and xgb_model.is_fitted():
            daily_loads = [item['day_load_tss'] for item in plan]
            xgb_results = xgb_model.predict_recursive_pmc(current_ctl, current_atl, daily_loads)
            xgb_forecast = {
                'final_tsb': xgb_results[-1]['tsb'],
                'final_ctl': xgb_results[-1]['ctl'],
                'model_type': 'xgboost',
            }

        return {
            "user_id": request.user_id,
            "generated_at": datetime.now().isoformat(),
            "plan_start": plan_start.isoformat(),
            "plan_duration_days": 7,
            "planning_rules": {
                "focus_sport": request.focus_sport,
                "allow_cross_training_recovery": request.allow_cross_training_recovery,
                "max_high_intensity_days": request.max_high_intensity_days,
                "min_rest_days": request.min_rest_days,
                "athlete_timezone": request.athlete_timezone,
            },
            "trigger_winner": trigger_decision.winner,
            "trigger_reason": trigger_decision.reason,
            "trigger_priority": trigger_decision.priority_score,
            "cooldown_state": cooldown_payload,
            "lock_state": lock_state,
            "current_status": {
                "CTL": round(current_ctl, 1),
                "ATL": round(current_atl, 1),
                "TSB": round(current_ctl - current_atl, 1),
            },
            "schedule": plan,
            "xgb_forecast": xgb_forecast,
            "mechanical_calibration": {
                "factor": calibration_result.mechanical_factor,
                "confidence": calibration_result.confidence,
                "uncertainty": calibration_result.uncertainty,
                "bounds": [calibration_result.lower_bound, calibration_result.upper_bound],
                "sample_size": calibration_result.sample_size,
                "conservative_mode": calibration_result.conservative_mode,
                "flags": calibration_result.flags,
            },
            "readiness": (
                {
                    "score": readiness_assessment.score,
                    "level": readiness_assessment.level,
                    "flags": readiness_assessment.flags,
                    "z_scores": readiness_assessment.z_scores,
                    "data_quality_score": readiness_assessment.data_quality_score,
                    "signal_quality": readiness_assessment.signal_quality,
                    "negative_signals_count": readiness_assessment.negative_signals_count,
                    "negative_signals": readiness_assessment.negative_signals,
                    "hysteresis_streak_days": readiness_assessment.hysteresis_streak_days,
                    "cooldown_active": readiness_assessment.cooldown_active,
                    "hard_override_allowed": readiness_assessment.hard_override_allowed,
                }
                if readiness_assessment else None
            ),
        }

    except HTTPException:
        raise
    except ValueError as e:
        if str(e).startswith("invariant_failed_"):
            logger.error(f"Invariant violation, plan rollback: {e}")
            raise HTTPException(status_code=409, detail=str(e))
        logger.error(f"Planning failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        logger.error(f"Planning failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


# --- Strava OAuth Endpoints ---

@app.get("/auth/strava")
def strava_auth_redirect():
    """Redirige l'utilisateur vers la page d'autorisation Strava."""
    from dotenv import load_dotenv
    load_dotenv()

    client_id = os.getenv("STRAVA_CLIENT_ID")
    if not client_id:
        raise HTTPException(status_code=500, detail="STRAVA_CLIENT_ID not configured")

    # In production, this should be the deployed frontend URL
    redirect_uri = os.getenv("STRAVA_REDIRECT_URI", "http://localhost:5173/oauth/strava/callback")
    scope = "read,activity:read_all"

    # Force consent to ensure updated scopes are granted (avoids stale previous grant reuse).
    approval_prompt = "force"
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": scope,
            "approval_prompt": approval_prompt,
        }
    )
    auth_url = f"https://www.strava.com/oauth/authorize?{query}"

    return {"auth_url": auth_url}


@app.post("/auth/strava/callback")
async def strava_auth_callback(
    code: Optional[str] = None,
    payload: Optional[StravaCallbackRequest] = Body(default=None),
):
    """
    Échange le code d'autorisation Strava contre un token d'accès.
    Crée ou met à jour l'utilisateur en base.
    """
    from dotenv import load_dotenv
    import httpx
    load_dotenv()

    client_id = os.getenv("STRAVA_CLIENT_ID")
    client_secret = os.getenv("STRAVA_CLIENT_SECRET")

    if not client_id or not client_secret:
        raise HTTPException(status_code=500, detail="Strava credentials not configured")

    auth_code = code or (payload.code if payload else None)
    if not auth_code:
        raise HTTPException(status_code=422, detail="Missing authorization code")

    # Exchange code for token
    async with httpx.AsyncClient() as client:
        response = await client.post(
            "https://www.strava.com/oauth/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": auth_code,
                "grant_type": "authorization_code",
            }
        )

    if response.status_code != 200:
        raise HTTPException(status_code=400, detail=f"Strava token exchange failed: {response.text}")

    token_data = response.json()
    granted_scope = token_data.get("scope") or (payload.scope if payload else None)
    if not _has_activity_read_scope(granted_scope):
        raise HTTPException(
            status_code=400,
            detail=(
                "Strava token is missing activity read scope. "
                "Reconnect and accept activity permissions (activity:read or activity:read_all)."
            ),
        )

    athlete = token_data.get("athlete", {})

    # Find or create user
    strava_id = str(athlete.get("id"))
    email = f"strava_{strava_id}@smartcoach.app"  # Strava doesn't always provide email

    user = db_client.get_user_by_email(email)
    if not user:
        user_id = db_client.create_user(
            name=f"{athlete.get('firstname', '')} {athlete.get('lastname', '')}".strip(),
            email=email,
            ftp=athlete.get('ftp', 200),
            hr_max=190,
            hr_rest=50,
            weight_kg=float(athlete.get('weight', 70)),
        )
    else:
        try:
            user_map = dict(user)
            user_id = str(user_map.get('id'))
        except Exception:
            user_id = str(user[0])

    try:
        db_client.set_user_strava_tokens(
            user_id=user_id,
            access_token=token_data.get("access_token"),
            refresh_token=token_data.get("refresh_token"),
            expires_at=token_data.get("expires_at"),
            scope=granted_scope,
        )
    except Exception:
        logger.error("Failed to persist Strava tokens in user metadata", exc_info=True)

    return {
        "user_id": user_id,
        "athlete_name": f"{athlete.get('firstname', '')} {athlete.get('lastname', '')}",
        "access_token": token_data.get("access_token") or os.getenv("STRAVA_ACCESS_TOKEN"),
        "refresh_token": token_data.get("refresh_token") or os.getenv("STRAVA_REFRESH_TOKEN"),
        "expires_at": token_data.get("expires_at") or os.getenv("STRAVA_EXPIRES_AT"),
        "granted_scope": granted_scope,
    }


@app.post("/activities/strava/sync-missing-fit")
async def sync_missing_fit_from_strava(request: StravaSyncMissingFitRequest):
    """
    Récupère les activités Strava et importe uniquement les FIT manquants,
    en évitant les doublons via idempotency key par activity_id Strava.
    """
    imported = 0
    skipped_already_processed = 0
    skipped_processing = 0
    skipped_unavailable = 0
    failed = 0
    scanned = 0
    recalc_required = False
    recalc_error = None
    request_id = str(uuid.uuid4())
    error_samples: List[Dict[str, Optional[str]]] = []
    skipped_unavailable_confirmed = 0
    skipped_unavailable_unverified = 0

    def _record_error(stage: str, detail: str, strava_activity_id: Optional[str] = None):
        logger.error(
            "[strava-sync][%s] stage=%s activity_id=%s detail=%s",
            request_id,
            stage,
            strava_activity_id,
            detail,
        )
        if len(error_samples) < 15:
            error_samples.append(
                {
                    "stage": stage,
                    "strava_activity_id": strava_activity_id,
                    "detail": detail,
                }
            )

    logger.info(
        "[strava-sync][%s] start user_id=%s after=%s before=%s per_page=%s max_pages=%s",
        request_id,
        request.user_id,
        request.after,
        request.before,
        request.per_page,
        request.max_pages,
    )

    access_token, refresh_token, stored_tokens = _resolve_strava_tokens(
        request.user_id,
        request.access_token,
        request.refresh_token,
    )
    if not access_token:
        raise HTTPException(
            status_code=400,
            detail="Missing Strava access token. Provide access_token or set STRAVA_ACCESS_TOKEN in backend environment.",
        )

    token_refreshed = False
    refreshed_expires_at = None
    refresh_attempted = False

    def _safe_mark(idempotency_key: str, status: str, activity_id: Optional[str] = None):
        try:
            db_client.mark_upload_idempotency(request.user_id, idempotency_key, status=status, activity_id=activity_id)
        except Exception:
            logger.error(
                "Failed to mark idempotency event user=%s key=%s status=%s",
                request.user_id,
                idempotency_key,
                status,
                exc_info=True,
            )

    async with httpx.AsyncClient(timeout=60.0) as client:
        async def _authorized_get(url: str, params: Optional[Dict] = None):
            nonlocal access_token, refresh_token, token_refreshed, refreshed_expires_at, refresh_attempted

            resp = await client.get(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
            )
            if resp.status_code != 401:
                return resp

            if refresh_attempted:
                return resp

            refresh_attempted = True
            if not refresh_token:
                return resp

            refreshed_tokens = await _refresh_strava_access_token(refresh_token)
            access_token = str(refreshed_tokens.get("access_token"))
            refresh_token = str(refreshed_tokens.get("refresh_token") or refresh_token)
            refreshed_expires_at = refreshed_tokens.get("expires_at")
            token_refreshed = True

            refreshed_expires_at_int = None
            if refreshed_expires_at is not None:
                try:
                    refreshed_expires_at_int = int(refreshed_expires_at)
                except Exception:
                    refreshed_expires_at_int = None

            try:
                db_client.set_user_strava_tokens(
                    user_id=request.user_id,
                    access_token=access_token,
                    refresh_token=refresh_token,
                    expires_at=refreshed_expires_at_int,
                    scope=str(stored_tokens.get("scope") or ""),
                )
            except Exception:
                logger.error("Failed to persist refreshed Strava tokens", exc_info=True)

            return await client.get(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
            )

        for page in range(1, request.max_pages + 1):
            params = {
                "page": page,
                "per_page": request.per_page,
            }
            if request.after:
                params["after"] = int(request.after.timestamp())
            if request.before:
                params["before"] = int(request.before.timestamp())

            list_resp = await _authorized_get("https://www.strava.com/api/v3/athlete/activities", params=params)
            if list_resp.status_code == 401:
                raise HTTPException(
                    status_code=401,
                    detail=_strava_unauthorized_detail(list_resp, refresh_attempted, token_refreshed),
                )
            if list_resp.status_code != 200:
                raise HTTPException(
                    status_code=502,
                    detail=f"Strava activities fetch failed ({list_resp.status_code})",
                )

            activities = list_resp.json()
            if not isinstance(activities, list):
                raise HTTPException(status_code=502, detail="Unexpected Strava activities response format")
            if not activities:
                break

            for activity in activities:
                strava_activity_id = activity.get("id") if isinstance(activity, dict) else None
                if not strava_activity_id:
                    continue

                scanned += 1
                source_filename = f"strava_{strava_activity_id}.fit"
                idempotency_key = f"strava_activity_{strava_activity_id}"

                try:
                    claim = db_client.claim_upload_idempotency(request.user_id, idempotency_key, source_filename)
                except Exception as exc:
                    failed += 1
                    _record_error(
                        "idempotency_claim",
                        f"{type(exc).__name__}: {exc}",
                        strava_activity_id=str(strava_activity_id),
                    )
                    continue
                if claim == "duplicate_processed":
                    skipped_already_processed += 1
                    continue
                if claim == "duplicate_processing":
                    skipped_processing += 1
                    continue

                export_resp = await _authorized_get(f"https://www.strava.com/api/v3/activities/{strava_activity_id}/export_original")

                if export_resp.status_code == 404:
                    if request.diagnose_export_404:
                        details_resp = await _authorized_get(
                            f"https://www.strava.com/api/v3/activities/{strava_activity_id}"
                        )
                        if details_resp.status_code == 200:
                            _safe_mark(idempotency_key, status="processed", activity_id=None)
                            skipped_unavailable += 1
                            skipped_unavailable_confirmed += 1
                            _record_error(
                                "strava_export_unavailable",
                                "export_original returned 404 but activity details are accessible (likely no original file available via API)",
                                strava_activity_id=str(strava_activity_id),
                            )
                        elif details_resp.status_code in (401, 403):
                            _safe_mark(idempotency_key, status="failed", activity_id=None)
                            failed += 1
                            _record_error(
                                "strava_export_permission",
                                f"export_original=404 and activity_details={details_resp.status_code} (likely permission/token mismatch)",
                                strava_activity_id=str(strava_activity_id),
                            )
                        else:
                            _safe_mark(idempotency_key, status="processed", activity_id=None)
                            skipped_unavailable += 1
                            skipped_unavailable_unverified += 1
                            _record_error(
                                "strava_export_unavailable",
                                f"export_original=404 and activity_details={details_resp.status_code}",
                                strava_activity_id=str(strava_activity_id),
                            )
                    else:
                        _safe_mark(idempotency_key, status="processed", activity_id=None)
                        skipped_unavailable += 1
                    continue
                if export_resp.status_code == 401:
                    _safe_mark(idempotency_key, status="failed", activity_id=None)
                    raise HTTPException(
                        status_code=401,
                        detail=_strava_unauthorized_detail(export_resp, refresh_attempted, token_refreshed),
                    )
                if export_resp.status_code != 200:
                    _safe_mark(idempotency_key, status="failed", activity_id=None)
                    failed += 1
                    _record_error(
                        "strava_export",
                        f"Unexpected status {export_resp.status_code}",
                        strava_activity_id=str(strava_activity_id),
                    )
                    logger.warning(
                        "Strava export failed for activity %s with status %s",
                        strava_activity_id,
                        export_resp.status_code,
                    )
                    continue

                try:
                    raw_filename = _extract_filename_from_headers(export_resp.headers, source_filename)
                    fit_bytes = _normalize_fit_payload(export_resp.content, raw_filename)
                except Exception:
                    _safe_mark(idempotency_key, status="failed", activity_id=None)
                    failed += 1
                    _record_error(
                        "fit_decode",
                        "Failed to decode Strava export payload",
                        strava_activity_id=str(strava_activity_id),
                    )
                    logger.error(
                        "Failed to decode Strava export payload for activity %s",
                        strava_activity_id,
                        exc_info=True,
                    )
                    continue

                if not fit_bytes:
                    _safe_mark(idempotency_key, status="failed", activity_id=None)
                    failed += 1
                    _record_error(
                        "fit_decode",
                        "Decoded FIT payload is empty",
                        strava_activity_id=str(strava_activity_id),
                    )
                    continue

                temp_path = None
                try:
                    with tempfile.NamedTemporaryFile(mode="wb", suffix=".fit", delete=False) as temp_fit:
                        temp_fit.write(fit_bytes)
                        temp_path = temp_fit.name

                    activity_id = process_fit_file(
                        file_path=temp_path,
                        user_id=request.user_id,
                        original_filename=source_filename,
                        db_client=db_client,
                        physio_engine=physio_engine,
                    )
                    if not activity_id:
                        _safe_mark(idempotency_key, status="failed", activity_id=None)
                        failed += 1
                        continue

                    _safe_mark(idempotency_key, status="processed", activity_id=activity_id)
                    imported += 1
                    recalc_required = True
                except Exception:
                    _safe_mark(idempotency_key, status="failed", activity_id=None)
                    failed += 1
                    _record_error(
                        "fit_process",
                        "process_fit_file raised exception",
                        strava_activity_id=str(strava_activity_id),
                    )
                    logger.error("Strava FIT processing failed for activity %s", strava_activity_id, exc_info=True)
                finally:
                    if temp_path and os.path.exists(temp_path):
                        os.remove(temp_path)

            if len(activities) < request.per_page:
                break

    if recalc_required:
        try:
            recalculate_pmc(request.user_id, db_client, physio_engine)
        except Exception as exc:
            recalc_error = str(exc)
            _record_error("recalculate_pmc", f"{type(exc).__name__}: {exc}")
            logger.error("PMC recalculation failed after Strava sync", exc_info=True)

    logger.info(
        "[strava-sync][%s] done scanned=%s imported=%s failed=%s skipped_processed=%s skipped_processing=%s skipped_unavailable=%s refreshed=%s",
        request_id,
        scanned,
        imported,
        failed,
        skipped_already_processed,
        skipped_processing,
        skipped_unavailable,
        token_refreshed,
    )

    no_success_outcome = (
        scanned > 0
        and imported == 0
        and skipped_already_processed == 0
        and skipped_processing == 0
        and skipped_unavailable == 0
        and failed > 0
    )
    if no_success_outcome:
        raise HTTPException(
            status_code=502,
            detail={
                "message": "Strava sync failed for all scanned activities",
                "request_id": request_id,
                "scanned": scanned,
                "failed": failed,
                "error_samples": error_samples,
            },
        )

    return {
        "request_id": request_id,
        "message": "Strava FIT sync completed",
        "user_id": request.user_id,
        "scanned": scanned,
        "imported": imported,
        "skipped_already_processed": skipped_already_processed,
        "skipped_processing": skipped_processing,
        "skipped_unavailable": skipped_unavailable,
        "skipped_unavailable_confirmed": skipped_unavailable_confirmed,
        "skipped_unavailable_unverified": skipped_unavailable_unverified,
        "failed": failed,
        "token_refreshed": token_refreshed,
        "refreshed_expires_at": refreshed_expires_at,
        "recalc_error": recalc_error,
        "error_samples": error_samples,
    }


@app.post("/activities/strava/potential-fit-count")
async def estimate_strava_potential_fit_count(request: StravaPotentialFitRequest):
    """
    Estimate how many activities from the last N days could provide a FIT export.
    This endpoint does not import anything.
    """
    access_token, refresh_token, _ = _resolve_strava_tokens(
        request.user_id,
        request.access_token,
        request.refresh_token,
    )
    if not access_token:
        raise HTTPException(
            status_code=400,
            detail="Missing Strava access token. Reconnect Strava first.",
        )

    request_id = str(uuid.uuid4())
    since = datetime.utcnow() - timedelta(days=request.days)
    since_epoch = int(since.timestamp())

    scanned = 0
    export_available = 0
    export_unavailable = 0
    permission_blocked = 0
    probe_failed = 0
    token_refreshed = False
    refresh_attempted = False

    async with httpx.AsyncClient(timeout=45.0) as client:
        async def _authorized_get(url: str, params: Optional[Dict] = None):
            nonlocal access_token, refresh_token, token_refreshed, refresh_attempted

            resp = await client.get(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
            )
            if resp.status_code != 401:
                return resp

            if refresh_attempted or not refresh_token:
                return resp

            refresh_attempted = True
            refreshed_tokens = await _refresh_strava_access_token(refresh_token)
            access_token = str(refreshed_tokens.get("access_token"))
            refresh_token = str(refreshed_tokens.get("refresh_token") or refresh_token)
            token_refreshed = True
            return await client.get(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
            )

        for page in range(1, request.max_pages + 1):
            list_resp = await _authorized_get(
                "https://www.strava.com/api/v3/athlete/activities",
                params={
                    "after": since_epoch,
                    "page": page,
                    "per_page": request.per_page,
                },
            )
            if list_resp.status_code == 401:
                raise HTTPException(
                    status_code=401,
                    detail=_strava_unauthorized_detail(list_resp, refresh_attempted, token_refreshed),
                )
            if list_resp.status_code != 200:
                raise HTTPException(
                    status_code=502,
                    detail=f"Strava activities fetch failed ({list_resp.status_code})",
                )

            activities = list_resp.json()
            if not isinstance(activities, list) or not activities:
                break

            for activity in activities:
                activity_id = activity.get("id") if isinstance(activity, dict) else None
                if not activity_id:
                    continue
                scanned += 1

                export_resp = await _authorized_get(
                    f"https://www.strava.com/api/v3/activities/{activity_id}/export_original"
                )
                if export_resp.status_code == 200:
                    export_available += 1
                elif export_resp.status_code == 404:
                    export_unavailable += 1
                elif export_resp.status_code in (401, 403):
                    permission_blocked += 1
                else:
                    probe_failed += 1

            if len(activities) < request.per_page:
                break

    return {
        "request_id": request_id,
        "user_id": request.user_id,
        "window_days": request.days,
        "scanned": scanned,
        "could_import_fit": export_available,
        "unavailable_export": export_unavailable,
        "permission_blocked": permission_blocked,
        "probe_failed": probe_failed,
        "token_refreshed": token_refreshed,
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
