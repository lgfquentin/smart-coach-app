from datetime import date

import pandas as pd
from fastapi.testclient import TestClient

import src.main as main_app


def _mock_user_history():
    dates = pd.date_range("2025-01-01", periods=30, freq="D")
    return pd.DataFrame(
        {
            "date": dates,
            "load_total": [70.0] * 30,
            "ctl": [55.0 + (i * 0.1) for i in range(30)],
            "atl": [52.0 + (i * 0.1) for i in range(30)],
            "tsb": [3.0] * 30,
        }
    )


def _mock_activity_history():
    return pd.DataFrame(
        {
            "start_time": pd.date_range("2025-01-01", periods=24, freq="D"),
            "sport": ["running"] * 24,
            "tss": [70.0 + i for i in range(24)],
            "trimp": [62.0 + (0.9 * i) for i in range(24)],
            "total_time_sec": [3600] * 24,
        }
    )


def _base_payload():
    return {
        "user_id": "user-test-123",
        "target_date": date.today().isoformat(),
        "target_tss": 500,
        "fixed_events": [],
        "focus_sport": "running",
        "allow_cross_training_recovery": False,
        "max_high_intensity_days": 2,
        "min_rest_days": 1,
    }


def _high_quality_readiness_context():
    return {
        "hrv_rmssd": 20,
        "sleep_hours": 4.5,
        "srpe_fatigue": 9.0,
        "pain_score": 8.0,
        "hrv_history": [45, 46, 44, 47, 48, 46, 45, 47, 46, 45],
        "sleep_history": [7.2, 7.1, 7.0, 7.3, 7.1, 7.2, 7.0, 7.1, 7.2, 7.0],
        "srpe_history": [4.0, 4.2, 4.1, 4.0, 4.3, 4.1, 4.2, 4.0, 4.1, 4.2],
        "pain_history": [2.0, 2.2, 2.1, 2.0, 2.1, 2.2, 2.0, 2.1, 2.2, 2.0],
        "recent_negative_counts": [3],
    }


def _patch_planning_dependencies(monkeypatch):
    monkeypatch.setattr(main_app.db_client, "get_user_history", lambda _user_id: _mock_user_history())
    monkeypatch.setattr(
        main_app.db_client,
        "get_activity_history_for_calibration",
        lambda _user_id, lookback_days=180: _mock_activity_history(),
    )
    monkeypatch.setattr(main_app.db_client, "save_training_plan", lambda _user_id, plan_items, **kwargs: None)
    monkeypatch.setattr(main_app.db_client, "claim_replan_slot", lambda _user_id, now_local, bypass, trigger_winner, conn=None: {
        "window_start": now_local,
        "replans_24h": 1,
        "last_hard_override_at": now_local if bypass else None,
        "last_replan_at": now_local,
        "bypass_count_24h": 1 if bypass else 0,
        "lock_until": None,
    })
    monkeypatch.setattr(main_app.db_client, "next_plan_version", lambda _user_id, conn=None: 1)
    monkeypatch.setattr(main_app.db_client, "log_plan_audit", lambda **kwargs: None)
    monkeypatch.setattr(main_app.db_client, "get_active_plan_run", lambda _user_id, conn=None: None)
    monkeypatch.setattr(main_app.db_client, "create_plan_run", lambda user_id, plan_version, trigger_winner, trigger_priority, reason, conn: "run-1")
    monkeypatch.setattr(main_app.db_client, "supersede_plan_run", lambda old_run_id, new_run_id, conn: None)


class TestPlanningGenerateEndpoint:
    def test_replan_forbidden_during_activity(self, monkeypatch):
        _patch_planning_dependencies(monkeypatch)
        client = TestClient(main_app.app)
        payload = _base_payload()
        payload["activity_in_progress"] = True
        response = client.post("/planning/generate", json=payload)
        assert response.status_code == 409

    def test_hard_override_triggers_on_high_quality_red(self, monkeypatch):
        _patch_planning_dependencies(monkeypatch)
        client = TestClient(main_app.app)

        payload = _base_payload()
        payload["readiness_context"] = _high_quality_readiness_context()

        response = client.post("/planning/generate", json=payload)
        assert response.status_code == 200
        body = response.json()

        assert body["readiness"]["level"] == "red"
        assert body["readiness"]["hard_override_allowed"] is True
        assert "kill_switch_readiness_red" in body["schedule"][0]["safety_flags"]
        assert body["trigger_winner"] in {"none", "standard_load_delta", "critical_load_delta", "knee_red", "match_j_minus_1"}

    def test_explainability_contract_fields_present_on_each_plan_item(self, monkeypatch):
        _patch_planning_dependencies(monkeypatch)
        client = TestClient(main_app.app)
        payload = _base_payload()
        response = client.post("/planning/generate", json=payload)
        assert response.status_code == 200
        body = response.json()

        required = {
            "trigger_winner",
            "why",
            "amber_reduction_pct",
            "cooldown_state",
            "lock_state",
            "safety_flags",
        }
        for item in body["schedule"]:
            assert required.issubset(item.keys())

        assert "cooldown_state" in body
        assert "lock_state" in body

    def test_fail_safe_blocks_hard_override_on_low_quality(self, monkeypatch):
        _patch_planning_dependencies(monkeypatch)
        client = TestClient(main_app.app)

        payload = _base_payload()
        payload["readiness_context"] = {
            "hrv_rmssd": 20,
            "sleep_hours": 4.5,
            "srpe_fatigue": None,
            "pain_score": None,
            "hrv_history": [45, 46, 44, 47, 48, 46, 45, 47, 46, 45],
            "sleep_history": [7.2, 7.1, 7.0, 7.3, 7.1, 7.2, 7.0, 7.1, 7.2, 7.0],
            "srpe_history": None,
            "pain_history": None,
            "recent_negative_counts": [3],
        }

        response = client.post("/planning/generate", json=payload)
        assert response.status_code == 200
        body = response.json()

        assert body["readiness"]["level"] == "red"
        assert body["readiness"]["data_quality_score"] < 0.55
        assert body["readiness"]["hard_override_allowed"] is False
        assert "kill_switch_readiness_red" not in body["schedule"][0]["safety_flags"]
        assert "kill_switch_soft_guard" in body["schedule"][0]["safety_flags"]

    def test_cooldown_48h_blocks_hard_override(self, monkeypatch):
        _patch_planning_dependencies(monkeypatch)
        client = TestClient(main_app.app)

        payload = _base_payload()
        context = _high_quality_readiness_context()
        context["hours_since_last_hard_override"] = 24
        payload["readiness_context"] = context

        response = client.post("/planning/generate", json=payload)
        assert response.status_code == 200
        body = response.json()

        assert body["readiness"]["level"] == "red"
        assert body["readiness"]["cooldown_active"] is True
        assert body["readiness"]["hard_override_allowed"] is False
        assert "kill_switch_readiness_red" not in body["schedule"][0]["safety_flags"]
        assert "readiness_cooldown_active" in body["schedule"][0]["safety_flags"]

    def test_neutral_fallback_blocks_readiness_override_when_core_signals_missing(self, monkeypatch):
        _patch_planning_dependencies(monkeypatch)
        client = TestClient(main_app.app)

        payload = _base_payload()
        payload["readiness_context"] = {
            "hrv_rmssd": None,
            "sleep_hours": None,
            "srpe_fatigue": None,
            "pain_score": 9.0,
            "hrv_history": [45, 46, 44, 47, 48, 46, 45, 47, 46, 45],
            "sleep_history": [7.2, 7.1, 7.0, 7.3, 7.1, 7.2, 7.0, 7.1, 7.2, 7.0],
            "srpe_history": [4.0, 4.2, 4.1, 4.0, 4.3, 4.1, 4.2, 4.0, 4.1, 4.2],
            "pain_history": [2.0, 2.2, 2.1, 2.0, 2.1, 2.2, 2.0, 2.1, 2.2, 2.0],
            "recent_negative_counts": [3],
            "hours_since_last_hard_override": 12,
        }

        response = client.post("/planning/generate", json=payload)
        assert response.status_code == 200
        body = response.json()

        assert body["readiness"]["score"] == 50.0
        assert body["readiness"]["level"] == "green"
        assert body["readiness"]["hard_override_allowed"] is False
        assert "readiness_neutral_fallback_missing_core_signals" in body["readiness"]["flags"]
        assert "kill_switch_readiness_red" not in body["schedule"][0]["safety_flags"]
