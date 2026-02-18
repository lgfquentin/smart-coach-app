from fastapi import FastAPI, UploadFile, File, HTTPException, BackgroundTasks, Header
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
from typing import List, Optional, Dict
from pydantic import BaseModel, Field
from datetime import date, datetime, timedelta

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
    access_token: str
    after: Optional[datetime] = None
    before: Optional[datetime] = None
    per_page: int = Field(default=100, ge=1, le=200)
    max_pages: int = Field(default=20, ge=1, le=200)


def _log_rollback_event(user_id: str, event_type: str, details: Dict):
    logger.error(f"[ROLLBACK-GUARD] {event_type} for user={user_id} details={details}")
    try:
        db_client.log_monitoring_event(user_id, event_type=event_type, severity="high", details=details)
    except Exception:
        logger.error("Failed to persist rollback monitoring event", exc_info=True)


def _extract_filename_from_headers(headers: Dict, fallback: str) -> str:
    content_disposition = str(headers.get("content-disposition") or headers.get("Content-Disposition") or "")
    if "filename=" not in content_disposition:
        return fallback
    filename = content_disposition.split("filename=")[-1].strip().strip('"')
    return filename or fallback


def _normalize_fit_payload(raw_bytes: bytes, source_filename: str) -> bytes:
    if source_filename.lower().endswith(".gz"):
        return gzip.decompress(raw_bytes)
    return raw_bytes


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
        realized_session_tss = float((row.get("tss") if row and hasattr(row, "get") else 0.0) or 0.0)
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
    redirect_uri = os.getenv("STRAVA_REDIRECT_URI", "http://localhost:5173/auth/callback")
    scope = "read,activity:read_all,profile:read_all"

    auth_url = (
        f"https://www.strava.com/oauth/authorize"
        f"?client_id={client_id}"
        f"&redirect_uri={redirect_uri}"
        f"&response_type=code"
        f"&scope={scope}"
        f"&approval_prompt=auto"
    )

    return {"auth_url": auth_url}


@app.post("/auth/strava/callback")
async def strava_auth_callback(code: str):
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

    # Exchange code for token
    async with httpx.AsyncClient() as client:
        response = await client.post(
            "https://www.strava.com/oauth/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": code,
                "grant_type": "authorization_code",
            }
        )

    if response.status_code != 200:
        raise HTTPException(status_code=400, detail=f"Strava token exchange failed: {response.text}")

    token_data = response.json()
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

    return {
        "user_id": user_id,
        "athlete_name": f"{athlete.get('firstname', '')} {athlete.get('lastname', '')}",
        "access_token": token_data.get("access_token"),
        "refresh_token": token_data.get("refresh_token"),
        "expires_at": token_data.get("expires_at"),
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

    headers = {"Authorization": f"Bearer {request.access_token}"}

    async with httpx.AsyncClient(timeout=60.0) as client:
        for page in range(1, request.max_pages + 1):
            params = {
                "page": page,
                "per_page": request.per_page,
            }
            if request.after:
                params["after"] = int(request.after.timestamp())
            if request.before:
                params["before"] = int(request.before.timestamp())

            list_resp = await client.get(
                "https://www.strava.com/api/v3/athlete/activities",
                headers=headers,
                params=params,
            )
            if list_resp.status_code == 401:
                raise HTTPException(status_code=401, detail="Invalid or expired Strava access token")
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

                claim = db_client.claim_upload_idempotency(request.user_id, idempotency_key, source_filename)
                if claim == "duplicate_processed":
                    skipped_already_processed += 1
                    continue
                if claim == "duplicate_processing":
                    skipped_processing += 1
                    continue

                export_resp = await client.get(
                    f"https://www.strava.com/api/v3/activities/{strava_activity_id}/export_original",
                    headers=headers,
                )

                if export_resp.status_code == 404:
                    db_client.mark_upload_idempotency(request.user_id, idempotency_key, status="processed", activity_id=None)
                    skipped_unavailable += 1
                    continue
                if export_resp.status_code == 401:
                    db_client.mark_upload_idempotency(request.user_id, idempotency_key, status="failed", activity_id=None)
                    raise HTTPException(status_code=401, detail="Invalid or expired Strava access token")
                if export_resp.status_code != 200:
                    db_client.mark_upload_idempotency(request.user_id, idempotency_key, status="failed", activity_id=None)
                    failed += 1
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
                    db_client.mark_upload_idempotency(request.user_id, idempotency_key, status="failed", activity_id=None)
                    failed += 1
                    logger.error(
                        "Failed to decode Strava export payload for activity %s",
                        strava_activity_id,
                        exc_info=True,
                    )
                    continue

                if not fit_bytes:
                    db_client.mark_upload_idempotency(request.user_id, idempotency_key, status="failed", activity_id=None)
                    failed += 1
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
                        db_client.mark_upload_idempotency(request.user_id, idempotency_key, status="failed", activity_id=None)
                        failed += 1
                        continue

                    db_client.mark_upload_idempotency(
                        request.user_id,
                        idempotency_key,
                        status="processed",
                        activity_id=activity_id,
                    )
                    imported += 1
                    recalc_required = True
                except Exception:
                    db_client.mark_upload_idempotency(request.user_id, idempotency_key, status="failed", activity_id=None)
                    failed += 1
                    logger.error("Strava FIT processing failed for activity %s", strava_activity_id, exc_info=True)
                finally:
                    if temp_path and os.path.exists(temp_path):
                        os.remove(temp_path)

            if len(activities) < request.per_page:
                break

    if recalc_required:
        recalculate_pmc(request.user_id, db_client, physio_engine)

    return {
        "message": "Strava FIT sync completed",
        "user_id": request.user_id,
        "scanned": scanned,
        "imported": imported,
        "skipped_already_processed": skipped_already_processed,
        "skipped_processing": skipped_processing,
        "skipped_unavailable": skipped_unavailable,
        "failed": failed,
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
