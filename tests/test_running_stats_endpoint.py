from contextlib import contextmanager
from datetime import date, datetime, timezone

from fastapi.testclient import TestClient

import src.main as main_app


class _FakeResult:
    def __init__(self, one=None, many=None):
        self._one = one
        self._many = many or []

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._many


class _RunningStatsConn:
    def execute(self, query, params=None):
        sql = " ".join(str(query).split())
        if "DATE_TRUNC('week', start_time)::date AS week_start" in sql:
            return _FakeResult(
                many=[
                    {"week_start": date(2026, 2, 3), "sessions": 1, "distance_m": 7000.0},
                    {"week_start": date(2026, 2, 10), "sessions": 2, "distance_m": 17000.0},
                ]
            )

        if "COUNT(*) AS sessions" in sql and "FROM activities" in sql:
            return _FakeResult(
                one={
                    "sessions": 3,
                    "total_distance_m": 24000.0,
                    "total_time_sec": 7200.0,
                    "total_tss": 180.0,
                    "avg_hr": 145.5,
                    "max_hr": 178,
                    "longest_run_m": 12000.0,
                }
            )

        if "SELECT id, start_time, distance_meters, total_time_sec" in sql:
            return _FakeResult(
                many=[
                    {
                        "id": "run-1",
                        "start_time": datetime(2026, 2, 19, 8, 30, tzinfo=timezone.utc),
                        "distance_meters": 12000.0,
                        "total_time_sec": 3600.0,
                    },
                    {
                        "id": "run-2",
                        "start_time": datetime(2026, 2, 18, 8, 30, tzinfo=timezone.utc),
                        "distance_meters": 5000.0,
                        "total_time_sec": 1500.0,
                    },
                ]
            )

        if "ORDER BY distance_meters DESC" in sql:
            return _FakeResult(
                one={
                    "start_time": datetime(2026, 2, 19, 8, 30, tzinfo=timezone.utc),
                    "distance_meters": 12000.0,
                }
            )

        if "FROM daily_metrics" in sql:
            return _FakeResult(one={"date": date(2026, 2, 20), "ctl": 48.2, "atl": 56.1, "tsb": -7.9})

        return _FakeResult(one=None, many=[])


@contextmanager
def _fake_running_stats_connection():
    yield _RunningStatsConn()


def test_running_stats_endpoint_returns_expected_shape(monkeypatch):
    client = TestClient(main_app.app)
    monkeypatch.setattr(main_app.db_client, "get_connection", _fake_running_stats_connection)

    response = client.get("/users/user-1/running-stats?window_days=42&weekly_weeks=8")
    assert response.status_code == 200

    body = response.json()
    assert body["user_id"] == "user-1"
    assert body["overview"]["sessions"] == 3
    assert body["overview"]["total_distance_km"] == 24.0
    assert body["overview"]["avg_pace_min_per_km"] == 5.0
    assert body["best_efforts"]["5k"]["source_activity_id"] in {"run-1", "run-2"}
    assert len(body["weekly_distance"]) == 2
    assert body["load_snapshot"]["ctl"] == 48.2


def test_running_stats_endpoint_rejects_invalid_window(monkeypatch):
    client = TestClient(main_app.app)
    monkeypatch.setattr(main_app.db_client, "get_connection", _fake_running_stats_connection)

    response = client.get("/users/user-1/running-stats?window_days=3")
    assert response.status_code == 400
