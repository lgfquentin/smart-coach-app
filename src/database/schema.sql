-- Extensions
CREATE EXTENSION IF NOT EXISTS timescaledb;

-- 1. Users table (Données statiques)
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(100),
    email VARCHAR(255) UNIQUE,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    ftp INTEGER,               -- Functional Threshold Power (Watts)
    hr_max INTEGER,            -- Heart Rate Max (bpm)
    hr_rest INTEGER,           -- Heart Rate Rest (bpm)
    weight_kg DECIMAL(5, 2),   -- Poids du corps
    metadata JSONB             -- Flexible field for preferences
);

-- 2. Activities (Métadonnées de la séance)
CREATE TABLE IF NOT EXISTS activities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    start_time TIMESTAMPTZ NOT NULL,
    sport VARCHAR(50),         -- 'cycling', 'running', 'football'...
    sub_sport VARCHAR(50),
    total_time_sec INTEGER,
    distance_meters INTEGER,
    
    -- Metrics Agrégées
    tss DECIMAL(6, 2),
    normalized_power INTEGER,
    trimp DECIMAL(6, 2),
    avg_hr INTEGER,
    max_hr INTEGER,
    avg_power INTEGER,
    total_work_kj INTEGER,
    calories INTEGER,
    
    -- Source file info
    source_filename VARCHAR(255),
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Index pour requêter rapidement l'historique d'un user
CREATE INDEX IF NOT EXISTS idx_activities_user_date ON activities(user_id, start_time DESC);


-- 3. Activity Streams (1Hz Data) -> HYPERTABLE
-- Note: On utilise TIMESTAMPTZ pour la colonne temps, cclé de partitionnement TimescaleDB
CREATE TABLE IF NOT EXISTS activity_streams (
    time TIMESTAMPTZ NOT NULL,
    activity_id UUID REFERENCES activities(id) ON DELETE CASCADE,
    user_id UUID NOT NULL, -- Dénormalisé pour faciliter le partitionnement si besoin
    
    -- Sensor Data
    heart_rate INTEGER,
    power INTEGER,
    cadence INTEGER,
    speed DECIMAL(5, 2),   -- m/s
    altitude DECIMAL(7, 2), -- meters
    grade DECIMAL(4, 2),    -- % slope (0.05 = 5%)
    
    -- Computed Data
    gap_speed DECIMAL(5, 2), -- Gradient Adjusted Pace (for Running)
    
    PRIMARY KEY (time, activity_id) -- Clé composite obligatoire pour les hypertables
);

-- Transformation en Hypertable partitionnée par temps
SELECT create_hypertable('activity_streams', 'time', if_not_exists => TRUE);

-- Compression (Optionnel mais recommandé pour les gros volumes)
ALTER TABLE activity_streams SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'activity_id',
    timescaledb.compress_orderby = 'time'
);

-- Policy de compression : Compresser les données après 7 jours
SELECT add_compression_policy('activity_streams', INTERVAL '7 days', if_not_exists => TRUE);


-- 4. Daily Metrics (PMC - Performance Management Chart)
-- Table pivot pour stocker l'état de forme jour après jour
CREATE TABLE IF NOT EXISTS daily_metrics (
    date DATE NOT NULL,
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    
    -- Charges du jour (Somme des activités)
    load_total DECIMAL(6, 2), -- TSS Total
    
    -- État de forme (Calculé via Banister/Coggan)
    ctl DECIMAL(6, 2), -- Chronic Training Load (Fitness)
    atl DECIMAL(6, 2), -- Acute Training Load (Fatigue)
    tsb DECIMAL(6, 2), -- Training Stress Balance (Form)
    
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    
    PRIMARY KEY (user_id, date)
);

-- 5. Training Plans (Le Futur)
CREATE TABLE IF NOT EXISTS training_plans (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    date DATE NOT NULL,
    
    -- Ce qui est prévu
    target_load INTEGER,       -- TSS cible
    target_type VARCHAR(50),   -- 'active_recovery', 'endurance', 'tempo', 'threshold', 'vo2max', 'anaerobic'
    workout_name VARCHAR(255), -- Nom de la séance (e.g. "Sweet Spot 2x20'")
    workout_details JSONB,     -- Détails structurés de la séance
    
    -- Statut du plan
    is_completed BOOLEAN DEFAULT FALSE,
    compliance_score INTEGER,  -- 0-100% de respect
    
    -- Contexte de génération
    predicted_ctl DECIMAL(6, 2),
    predicted_tsb DECIMAL(6, 2),
    
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(user_id, date)
);

ALTER TABLE training_plans ADD COLUMN IF NOT EXISTS plan_version INTEGER DEFAULT 1;
ALTER TABLE training_plans ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT NOW();
ALTER TABLE training_plans ADD COLUMN IF NOT EXISTS trigger_winner VARCHAR(64);

CREATE TABLE IF NOT EXISTS planning_runtime_state (
    user_id UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    window_start TIMESTAMPTZ,
    replans_24h INTEGER DEFAULT 0,
    last_hard_override_at TIMESTAMPTZ,
    last_replan_at TIMESTAMPTZ,
    bypass_count_24h INTEGER DEFAULT 0,
    lock_until TIMESTAMPTZ,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

ALTER TABLE planning_runtime_state ADD COLUMN IF NOT EXISTS last_replan_at TIMESTAMPTZ;
ALTER TABLE planning_runtime_state ADD COLUMN IF NOT EXISTS bypass_count_24h INTEGER DEFAULT 0;

CREATE TABLE IF NOT EXISTS planning_audit_log (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    plan_version INTEGER NOT NULL,
    trigger_winner VARCHAR(64) NOT NULL,
    athlete_timezone VARCHAR(64),
    details JSONB,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS planning_plan_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    plan_version INTEGER NOT NULL,
    trigger_winner VARCHAR(64) NOT NULL,
    trigger_priority INTEGER NOT NULL,
    reason TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    superseded_by UUID NULL REFERENCES planning_plan_runs(id),
    is_active BOOLEAN DEFAULT TRUE
);

ALTER TABLE training_plans ADD COLUMN IF NOT EXISTS trigger_priority INTEGER DEFAULT 0;
ALTER TABLE training_plans ADD COLUMN IF NOT EXISTS plan_run_id UUID REFERENCES planning_plan_runs(id);

CREATE TABLE IF NOT EXISTS activity_ingestion_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    idempotency_key VARCHAR(128) NOT NULL,
    source_filename VARCHAR(255),
    status VARCHAR(32) NOT NULL,
    activity_id UUID NULL,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(user_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS planning_monitoring_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    event_type VARCHAR(128) NOT NULL,
    severity VARCHAR(16) NOT NULL,
    details JSONB,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
