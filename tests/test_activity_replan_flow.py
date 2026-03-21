from contextlib import contextmanager
from io import BytesIO
import zipfile

from fastapi.testclient import TestClient

import src.main as main_app


class _FakeConn:
    def execute(self, query, params=None):
        if "SELECT tss FROM activities" in query:
            return _FakeResult({"tss": 42.0})
        return _FakeResult({})


class _FakeResult:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


@contextmanager
def _fake_connection():
    yield _FakeConn()


def test_process_upload_task_triggers_post_activity_replan(monkeypatch, tmp_path):
    called = {"count": 0}

    monkeypatch.setattr(main_app, "process_fit_file", lambda **kwargs: "activity-1")
    monkeypatch.setattr(main_app, "recalculate_pmc", lambda user_id, db_client, physio_engine: None)
    monkeypatch.setattr(main_app.db_client, "mark_upload_idempotency", lambda *args, **kwargs: None)
    monkeypatch.setattr(main_app.db_client, "get_user_timezone", lambda user_id: "Europe/Paris")
    monkeypatch.setattr(main_app.db_client, "get_daily_realized_and_planned", lambda user_id, day_date: (42.0, 35.0))
    monkeypatch.setattr(main_app.db_client, "get_connection", _fake_connection)
    monkeypatch.setattr(main_app.compliance_monitor, "check_compliance", lambda user_id, activity_date: {"action_required": False})

    def _spy(**kwargs):
        called["count"] += 1
        return {"replanned": True, "trigger_winner": "standard_load_delta"}

    monkeypatch.setattr(main_app, "_post_activity_replan_if_needed", _spy)

    fit_path = tmp_path / "test.fit"
    fit_path.write_bytes(b"fake-fit-content")

    main_app.process_upload_task(str(fit_path), "user-1", "test.fit", "idem-key-1")
    assert called["count"] == 1


def test_upload_endpoint_handles_duplicate_idempotent(monkeypatch):
    client = TestClient(main_app.app)

    calls = {"n": 0}

    def _claim(user_id, idempotency_key, source_filename):
        calls["n"] += 1
        return "claimed" if calls["n"] == 1 else "duplicate_processed"

    monkeypatch.setattr(main_app.db_client, "claim_upload_idempotency", _claim)
    monkeypatch.setattr(main_app, "process_upload_task", lambda *args, **kwargs: None)

    files = {"file": ("a.fit", b"fit-bytes", "application/octet-stream")}
    headers = {"X-Idempotency-Key": "upload-key-123"}

    r1 = client.post("/activities/upload?user_id=user-1", files=files, headers=headers)
    assert r1.status_code == 200

    r2 = client.post("/activities/upload?user_id=user-1", files=files, headers=headers)
    assert r2.status_code == 200
    assert "already processed" in r2.json()["message"].lower()


def test_manual_validation_uses_same_replan_flow(monkeypatch):
    client = TestClient(main_app.app)

    monkeypatch.setattr(main_app.db_client, "get_user_timezone", lambda user_id: "Europe/Paris")
    monkeypatch.setattr(main_app.db_client, "get_connection", _fake_connection)
    monkeypatch.setattr(
        main_app,
        "_post_activity_replan_if_needed",
        lambda **kwargs: {"replanned": True, "trigger_winner": "critical_load_delta"},
    )

    payload = {
        "user_id": "user-1",
        "activity_date": "2026-02-18",
        "realized_session_tss": 55,
        "planned_session_tss": 30,
    }
    response = client.post("/activities/validate", json=payload)
    assert response.status_code == 200
    assert response.json()["replanned"] is True


class _FakeAsyncResponse:
    def __init__(self, status_code, payload=None, content=b"", headers=None):
        self.status_code = status_code
        self._payload = payload
        self.content = content
        self.headers = headers or {}

    def json(self):
        return self._payload


class _FakeAsyncClient:
    def __init__(self, responses, post_responses=None):
        self._responses = responses
        self._post_responses = post_responses or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url, headers=None, params=None):
        key = (url, (params or {}).get("page"))
        return self._responses[key]

    async def post(self, url, data=None):
        return self._post_responses[url]


def test_strava_sync_imports_missing_fit_without_duplicates(monkeypatch):
    client = TestClient(main_app.app)
    monkeypatch.setattr(main_app.db_client, "get_user_strava_tokens", lambda user_id: {})

    calls = {"recalc": 0, "mark": []}

    def _claim(user_id, idempotency_key, source_filename):
        if idempotency_key == "strava_activity_101":
            return "duplicate_processed"
        return "claimed"

    def _mark(user_id, idempotency_key, status, activity_id=None):
        calls["mark"].append((idempotency_key, status, activity_id))

    monkeypatch.setattr(main_app.db_client, "claim_upload_idempotency", _claim)
    monkeypatch.setattr(main_app.db_client, "mark_upload_idempotency", _mark)
    monkeypatch.setattr(main_app, "process_fit_file", lambda **kwargs: "activity-102")
    monkeypatch.setattr(
        main_app,
        "recalculate_pmc",
        lambda user_id, db_client, physio_engine: calls.__setitem__("recalc", calls["recalc"] + 1),
    )

    responses = {
        ("https://www.strava.com/api/v3/athlete/activities", 1): _FakeAsyncResponse(
            200,
            payload=[{"id": 101}, {"id": 102}],
        ),
        ("https://www.strava.com/api/v3/activities/102/export_original", None): _FakeAsyncResponse(
            200,
            content=b"fit-binary",
            headers={"content-disposition": 'attachment; filename="activity.fit"'},
        ),
        ("https://www.strava.com/api/v3/athlete/activities", 2): _FakeAsyncResponse(200, payload=[]),
    }

    monkeypatch.setattr(main_app.httpx, "AsyncClient", lambda timeout: _FakeAsyncClient(responses))

    response = client.post(
        "/activities/strava/sync-missing-fit",
        json={
            "user_id": "user-1",
            "access_token": "token-123",
            "per_page": 2,
            "max_pages": 2,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["scanned"] == 2
    assert body["imported"] == 1
    assert body["skipped_already_processed"] == 1
    assert body["failed"] == 0
    assert calls["recalc"] == 1
    assert ("strava_activity_102", "processed", "activity-102") in calls["mark"]


def test_strava_sync_marks_unavailable_fit_as_processed(monkeypatch):
    client = TestClient(main_app.app)
    monkeypatch.setattr(main_app.db_client, "get_user_strava_tokens", lambda user_id: {})

    marks = []

    monkeypatch.setattr(main_app.db_client, "claim_upload_idempotency", lambda *args, **kwargs: "claimed")
    monkeypatch.setattr(
        main_app.db_client,
        "mark_upload_idempotency",
        lambda user_id, idempotency_key, status, activity_id=None: marks.append((idempotency_key, status, activity_id)),
    )
    monkeypatch.setattr(main_app, "recalculate_pmc", lambda *args, **kwargs: None)

    responses = {
        ("https://www.strava.com/api/v3/athlete/activities", 1): _FakeAsyncResponse(200, payload=[{"id": 555}]),
        ("https://www.strava.com/api/v3/activities/555/export_original", None): _FakeAsyncResponse(404, payload={}),
        ("https://www.strava.com/api/v3/activities/555", None): _FakeAsyncResponse(200, payload={"id": 555}),
    }
    monkeypatch.setattr(main_app.httpx, "AsyncClient", lambda timeout: _FakeAsyncClient(responses))

    response = client.post(
        "/activities/strava/sync-missing-fit",
        json={"user_id": "user-1", "access_token": "token-123", "per_page": 10, "max_pages": 1},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["imported"] == 0
    assert body["skipped_unavailable"] == 1
    assert body["skipped_unavailable_confirmed"] == 1
    assert ("strava_activity_555", "processed", None) in marks


def test_strava_sync_uses_env_token_when_request_token_missing(monkeypatch):
    client = TestClient(main_app.app)
    monkeypatch.setattr(main_app.db_client, "get_user_strava_tokens", lambda user_id: {})

    seen_auth = {"value": None}

    class _HeadersSpyClient(_FakeAsyncClient):
        async def get(self, url, headers=None, params=None):
            seen_auth["value"] = (headers or {}).get("Authorization")
            return await super().get(url, headers=headers, params=params)

    monkeypatch.setenv("STRAVA_ACCESS_TOKEN", "env-token-abc")
    monkeypatch.setattr(main_app.db_client, "claim_upload_idempotency", lambda *args, **kwargs: "duplicate_processed")
    monkeypatch.setattr(main_app.db_client, "mark_upload_idempotency", lambda *args, **kwargs: None)
    monkeypatch.setattr(main_app, "recalculate_pmc", lambda *args, **kwargs: None)

    responses = {
        ("https://www.strava.com/api/v3/athlete/activities", 1): _FakeAsyncResponse(200, payload=[{"id": 11}]),
    }
    monkeypatch.setattr(main_app.httpx, "AsyncClient", lambda timeout: _HeadersSpyClient(responses))

    response = client.post(
        "/activities/strava/sync-missing-fit",
        json={"user_id": "user-1", "per_page": 10, "max_pages": 1},
    )

    assert response.status_code == 200
    assert seen_auth["value"] == "Bearer env-token-abc"


def test_strava_sync_uses_user_stored_token_when_request_missing(monkeypatch):
    client = TestClient(main_app.app)

    seen_auth = {"value": None}

    class _HeadersSpyClient(_FakeAsyncClient):
        async def get(self, url, headers=None, params=None):
            seen_auth["value"] = (headers or {}).get("Authorization")
            return await super().get(url, headers=headers, params=params)

    monkeypatch.setattr(
        main_app.db_client,
        "get_user_strava_tokens",
        lambda user_id: {"access_token": "db-token-xyz", "refresh_token": "db-refresh-xyz"},
    )
    monkeypatch.setattr(main_app.db_client, "claim_upload_idempotency", lambda *args, **kwargs: "duplicate_processed")
    monkeypatch.setattr(main_app.db_client, "mark_upload_idempotency", lambda *args, **kwargs: None)
    monkeypatch.setattr(main_app, "recalculate_pmc", lambda *args, **kwargs: None)

    responses = {
        ("https://www.strava.com/api/v3/athlete/activities", 1): _FakeAsyncResponse(200, payload=[{"id": 11}]),
    }
    monkeypatch.setattr(main_app.httpx, "AsyncClient", lambda timeout: _HeadersSpyClient(responses))

    response = client.post(
        "/activities/strava/sync-missing-fit",
        json={"user_id": "user-1", "per_page": 10, "max_pages": 1},
    )

    assert response.status_code == 200
    assert seen_auth["value"] == "Bearer db-token-xyz"


def test_strava_sync_refreshes_token_after_401(monkeypatch):
    client = TestClient(main_app.app)
    monkeypatch.setattr(main_app.db_client, "get_user_strava_tokens", lambda user_id: {})
    monkeypatch.setattr(main_app.db_client, "set_user_strava_tokens", lambda **kwargs: None)

    calls = {"activity_headers": []}

    class _RefreshClient(_FakeAsyncClient):
        async def get(self, url, headers=None, params=None):
            if "athlete/activities" in url:
                calls["activity_headers"].append((headers or {}).get("Authorization"))
            return await super().get(url, headers=headers, params=params)

    monkeypatch.setenv("STRAVA_CLIENT_ID", "client-1")
    monkeypatch.setenv("STRAVA_CLIENT_SECRET", "secret-1")
    monkeypatch.setenv("STRAVA_REFRESH_TOKEN", "refresh-1")
    monkeypatch.setattr(main_app.db_client, "claim_upload_idempotency", lambda *args, **kwargs: "duplicate_processed")
    monkeypatch.setattr(main_app.db_client, "mark_upload_idempotency", lambda *args, **kwargs: None)
    monkeypatch.setattr(main_app, "recalculate_pmc", lambda *args, **kwargs: None)

    responses = {
        ("https://www.strava.com/api/v3/athlete/activities", 1): _FakeAsyncResponse(401, payload={}),
    }

    refreshed_responses = {
        "https://www.strava.com/oauth/token": _FakeAsyncResponse(
            200,
            payload={
                "access_token": "new-access-token",
                "refresh_token": "new-refresh-token",
                "expires_at": 1893456000,
            },
        )
    }

    # First GET returns 401, second GET after refresh succeeds.
    class _StatefulRefreshClient(_RefreshClient):
        def __init__(self, responses, post_responses=None):
            super().__init__(responses, post_responses=post_responses)
            self._first = True

        async def get(self, url, headers=None, params=None):
            if (url, (params or {}).get("page")) == ("https://www.strava.com/api/v3/athlete/activities", 1):
                if self._first:
                    self._first = False
                    calls["activity_headers"].append((headers or {}).get("Authorization"))
                    return _FakeAsyncResponse(401, payload={})
                calls["activity_headers"].append((headers or {}).get("Authorization"))
                return _FakeAsyncResponse(200, payload=[])
            return await super().get(url, headers=headers, params=params)

    monkeypatch.setattr(
        main_app.httpx,
        "AsyncClient",
        lambda timeout=60.0: _StatefulRefreshClient(responses, post_responses=refreshed_responses),
    )

    response = client.post(
        "/activities/strava/sync-missing-fit",
        json={"user_id": "user-1", "access_token": "expired-token", "per_page": 10, "max_pages": 1},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["token_refreshed"] is True
    assert calls["activity_headers"][0] == "Bearer expired-token"
    assert calls["activity_headers"][1] == "Bearer new-access-token"


def test_strava_sync_returns_error_when_all_scanned_fail(monkeypatch):
    client = TestClient(main_app.app)
    monkeypatch.setattr(main_app.db_client, "get_user_strava_tokens", lambda user_id: {})

    monkeypatch.setattr(main_app.db_client, "claim_upload_idempotency", lambda *args, **kwargs: "claimed")
    monkeypatch.setattr(main_app.db_client, "mark_upload_idempotency", lambda *args, **kwargs: None)
    monkeypatch.setattr(main_app, "recalculate_pmc", lambda *args, **kwargs: None)

    responses = {
        ("https://www.strava.com/api/v3/athlete/activities", 1): _FakeAsyncResponse(200, payload=[{"id": 999}]),
        ("https://www.strava.com/api/v3/activities/999/export_original", None): _FakeAsyncResponse(500, payload={}),
    }
    monkeypatch.setattr(main_app.httpx, "AsyncClient", lambda timeout: _FakeAsyncClient(responses))

    response = client.post(
        "/activities/strava/sync-missing-fit",
        json={"user_id": "user-1", "access_token": "token-123", "per_page": 10, "max_pages": 1},
    )

    assert response.status_code == 502
    detail = response.json()["detail"]
    assert detail["message"] == "Strava sync failed for all scanned activities"
    assert detail["scanned"] == 1
    assert detail["failed"] == 1


def test_strava_sync_404_plus_forbidden_details_counts_as_failed(monkeypatch):
    client = TestClient(main_app.app)
    monkeypatch.setattr(main_app.db_client, "get_user_strava_tokens", lambda user_id: {})

    monkeypatch.setattr(main_app.db_client, "claim_upload_idempotency", lambda *args, **kwargs: "claimed")
    monkeypatch.setattr(main_app.db_client, "mark_upload_idempotency", lambda *args, **kwargs: None)
    monkeypatch.setattr(main_app, "recalculate_pmc", lambda *args, **kwargs: None)

    responses = {
        ("https://www.strava.com/api/v3/athlete/activities", 1): _FakeAsyncResponse(200, payload=[{"id": 777}]),
        ("https://www.strava.com/api/v3/activities/777/export_original", None): _FakeAsyncResponse(404, payload={}),
        ("https://www.strava.com/api/v3/activities/777", None): _FakeAsyncResponse(403, payload={}),
    }
    monkeypatch.setattr(main_app.httpx, "AsyncClient", lambda timeout: _FakeAsyncClient(responses))

    response = client.post(
        "/activities/strava/sync-missing-fit",
        json={"user_id": "user-1", "access_token": "token-123", "per_page": 10, "max_pages": 1},
    )

    assert response.status_code == 502
    detail = response.json()["detail"]
    assert detail["failed"] == 1


def test_upload_zip_imports_fit_and_skips_duplicates(monkeypatch):
    client = TestClient(main_app.app)

    calls = {"recalc": 0, "claims": []}

    def _claim(user_id, idempotency_key, source_filename):
        calls["claims"].append(idempotency_key)
        if len(calls["claims"]) == 1:
            return "claimed"
        return "duplicate_processed"

    monkeypatch.setattr(main_app.db_client, "claim_upload_idempotency", _claim)
    monkeypatch.setattr(main_app.db_client, "mark_upload_idempotency", lambda *args, **kwargs: None)
    monkeypatch.setattr(main_app, "process_fit_file", lambda **kwargs: "activity-zip-1")
    monkeypatch.setattr(
        main_app,
        "recalculate_pmc",
        lambda user_id, db_client, physio_engine: calls.__setitem__("recalc", calls["recalc"] + 1),
    )

    zip_buffer = BytesIO()
    with zipfile.ZipFile(zip_buffer, "w") as zf:
        zf.writestr("session-1.fit", b"fit-content-1")
        zf.writestr("session-1-duplicate.fit", b"fit-content-1")
    zip_buffer.seek(0)

    response = client.post(
        "/activities/upload-zip?user_id=user-1",
        files={"file": ("batch.zip", zip_buffer.getvalue(), "application/zip")},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["scanned"] == 2
    assert body["imported"] == 1
    assert body["duplicate_processed"] == 1
    assert body["failed"] == 0
    assert calls["recalc"] == 1


def test_strava_potential_fit_count_reports_available_and_unavailable(monkeypatch):
    client = TestClient(main_app.app)

    monkeypatch.setattr(main_app.db_client, "get_user_strava_tokens", lambda user_id: {})

    responses = {
        ("https://www.strava.com/api/v3/athlete/activities", 1): _FakeAsyncResponse(
            200,
            payload=[{"id": 10}, {"id": 20}],
        ),
        ("https://www.strava.com/api/v3/activities/10/export_original", None): _FakeAsyncResponse(200, payload={}),
        ("https://www.strava.com/api/v3/activities/20/export_original", None): _FakeAsyncResponse(404, payload={}),
    }
    monkeypatch.setattr(main_app.httpx, "AsyncClient", lambda timeout: _FakeAsyncClient(responses))

    response = client.post(
        "/activities/strava/potential-fit-count",
        json={"user_id": "user-1", "access_token": "token-123", "days": 14, "per_page": 10, "max_pages": 1},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["window_days"] == 14
    assert body["scanned"] == 2
    assert body["could_import_fit"] == 1
    assert body["unavailable_export"] == 1
