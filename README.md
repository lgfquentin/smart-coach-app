# Smart Coach App

Smart Coach App is a training-planning backend + frontend focused on daily coaching decisions.

It is designed to generate weekly plans, then adapt them automatically from real activity data (FIT uploads or manual validation), while enforcing strict safety constraints.

## Goal

The main product goal is **match-day freshness first** with adaptive planning around real life events.

Core principles:
- prioritize upcoming match freshness over everything else
- adapt from actual vs planned load
- enforce hard constraints (knee safety, J-1 cap, no replanning during activity)
- keep planning explainable (`trigger_winner`, `why`, risk flags, cooldown/lock state)

## Key Features

- Weekly plan generation with sport focus (`running`, `cycling`, `football`)
- Fixed events support (for example match/training events in calendar)
- Readiness-aware adjustments (HRV/fatigue/sleep optional)
- Knee safety rule (`knee >= 3` converts running to bike)
- J-1 hard cap (`<= 25 TSS`)
- Post-activity replanning from:
  - FIT upload (`/activities/upload`)
  - manual activity validation (`/activities/validate`)
- Cooldown and lock to prevent plan oscillations
- Idempotent upload processing to avoid duplicate treatment
- Plan run audit trail with supersede history

## Project Structure

- `src/main.py` - FastAPI entrypoint and orchestration
- `src/models/` - planners and prescriptors (including genetic planner)
- `src/features/` - physiology, readiness, policy, compliance logic
- `src/services/` - FIT ingestion and processing flows
- `src/database/` - schema and DB client
- `src/data/workout_library.json` - workout library (bike/run/mobility)
- `frontend/` - React + Vite UI
- `tests/` - unit and integration tests

## Tech Stack

- Backend: Python, FastAPI, PostgreSQL/TimescaleDB
- ML/Optimization: XGBoost, PyGAD
- Frontend: React, Vite
- Testing: pytest

## Getting Started

### 1) Install dependencies

```bash
pip install -r requirements.txt
```

Frontend:

```bash
cd frontend
npm install
```

### 2) Initialize database schema

Run `src/database/schema.sql` on your PostgreSQL/TimescaleDB instance.

### 3) Run backend

```bash
uvicorn src.main:app --reload --host 0.0.0.0 --port 8000
```

### 4) Run frontend

```bash
cd frontend
npm run dev
```

## API Highlights

- `POST /planning/generate` - generate/replan 7-day schedule
- `POST /activities/upload` - upload FIT file (background processing)
- `POST /activities/validate` - manual activity validation + same replan flow
- `GET /users/{user_id}/history` - user daily history
- `GET /users/{user_id}/compliance/{date}` - compliance status for a date

## Explainability Contract

Each planned day includes safety and decision fields:
- `trigger_winner`
- `why`
- `amber_reduction_pct`
- `cooldown_state`
- `lock_state`
- `safety_flags`

## Quality and Safety

Current critical invariants:
- no replan during ongoing activity
- J-1 day load cannot exceed 25 TSS
- if knee safety rule is active, no running session remains in the plan

Violations are rejected before persistence and logged for monitoring.

## Tests

Run all tests:

```bash
pytest
```

## Notes

This repository is currently optimized for a specific athlete profile and strict coaching logic. Generalized multi-profile behavior can be added later on top of this stable safety-first base.
