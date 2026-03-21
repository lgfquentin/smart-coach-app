import httpx
import asyncio
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import src.main as main_app


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = "error"

    def json(self):
        return self._payload


class _FakeAsyncClient:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, data=None):
        return self._response


def test_strava_callback_falls_back_to_env_tokens(monkeypatch):
    monkeypatch.setenv("STRAVA_CLIENT_ID", "client-1")
    monkeypatch.setenv("STRAVA_CLIENT_SECRET", "secret-1")
    monkeypatch.setenv("STRAVA_ACCESS_TOKEN", "env-access-token")
    monkeypatch.setenv("STRAVA_REFRESH_TOKEN", "env-refresh-token")
    monkeypatch.setenv("STRAVA_EXPIRES_AT", "1893456000")

    response = _FakeResponse(
        200,
        {
            "scope": "read,activity:read_all,profile:read_all",
            "athlete": {
                "id": 99,
                "firstname": "Test",
                "lastname": "Athlete",
            }
        },
    )
    monkeypatch.setattr(httpx, "AsyncClient", lambda: _FakeAsyncClient(response))
    monkeypatch.setattr(main_app.db_client, "get_user_by_email", lambda email: {"id": "user-1"})
    monkeypatch.setattr(main_app.db_client, "set_user_strava_tokens", lambda **kwargs: None)

    result = asyncio.run(main_app.strava_auth_callback(code="abc"))

    assert result["user_id"] == "user-1"
    assert result["access_token"] == "env-access-token"
    assert result["refresh_token"] == "env-refresh-token"
    assert result["expires_at"] == "1893456000"


def test_strava_callback_rejects_missing_activity_scope(monkeypatch):
    monkeypatch.setenv("STRAVA_CLIENT_ID", "client-1")
    monkeypatch.setenv("STRAVA_CLIENT_SECRET", "secret-1")

    response = _FakeResponse(
        200,
        {
            "scope": "read,profile:read_all",
            "athlete": {
                "id": 99,
                "firstname": "Test",
                "lastname": "Athlete",
            },
            "access_token": "token-1",
        },
    )

    monkeypatch.setattr(httpx, "AsyncClient", lambda: _FakeAsyncClient(response))
    monkeypatch.setattr(main_app.db_client, "set_user_strava_tokens", lambda **kwargs: None)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(main_app.strava_auth_callback(code="abc"))

    assert exc.value.status_code == 400
    assert "missing activity read scope" in str(exc.value.detail).lower()


def test_strava_callback_accepts_json_body_code(monkeypatch):
    client = TestClient(main_app.app)

    monkeypatch.setenv("STRAVA_CLIENT_ID", "client-1")
    monkeypatch.setenv("STRAVA_CLIENT_SECRET", "secret-1")

    response = _FakeResponse(
        200,
        {
            "scope": "read,activity:read_all",
            "athlete": {
                "id": 99,
                "firstname": "Test",
                "lastname": "Athlete",
            },
            "access_token": "token-1",
            "refresh_token": "refresh-1",
            "expires_at": 1893456000,
        },
    )

    monkeypatch.setattr(httpx, "AsyncClient", lambda: _FakeAsyncClient(response))
    monkeypatch.setattr(main_app.db_client, "get_user_by_email", lambda email: {"id": "user-1"})
    monkeypatch.setattr(main_app.db_client, "set_user_strava_tokens", lambda **kwargs: None)

    resp = client.post("/auth/strava/callback", json={"code": "abc"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["user_id"] == "user-1"


def test_strava_callback_persists_tokens_in_user_metadata(monkeypatch):
    client = TestClient(main_app.app)

    monkeypatch.setenv("STRAVA_CLIENT_ID", "client-1")
    monkeypatch.setenv("STRAVA_CLIENT_SECRET", "secret-1")

    response = _FakeResponse(
        200,
        {
            "scope": "read,activity:read_all",
            "athlete": {
                "id": 99,
                "firstname": "Test",
                "lastname": "Athlete",
            },
            "access_token": "token-abc",
            "refresh_token": "refresh-abc",
            "expires_at": 1893456000,
        },
    )

    saved = {}
    monkeypatch.setattr(httpx, "AsyncClient", lambda: _FakeAsyncClient(response))
    monkeypatch.setattr(main_app.db_client, "get_user_by_email", lambda email: {"id": "user-1"})
    monkeypatch.setattr(
        main_app.db_client,
        "set_user_strava_tokens",
        lambda **kwargs: saved.update(kwargs),
    )

    resp = client.post("/auth/strava/callback", json={"code": "abc", "scope": "read,activity:read_all"})
    assert resp.status_code == 200
    assert saved["user_id"] == "user-1"
    assert saved["access_token"] == "token-abc"
    assert saved["refresh_token"] == "refresh-abc"


def test_strava_callback_uses_scope_from_payload_when_missing_in_token_response(monkeypatch):
    client = TestClient(main_app.app)

    monkeypatch.setenv("STRAVA_CLIENT_ID", "client-1")
    monkeypatch.setenv("STRAVA_CLIENT_SECRET", "secret-1")

    response = _FakeResponse(
        200,
        {
            "athlete": {
                "id": 99,
                "firstname": "Test",
                "lastname": "Athlete",
            },
            "access_token": "token-1",
        },
    )

    monkeypatch.setattr(httpx, "AsyncClient", lambda: _FakeAsyncClient(response))
    monkeypatch.setattr(main_app.db_client, "get_user_by_email", lambda email: {"id": "user-1"})
    monkeypatch.setattr(main_app.db_client, "set_user_strava_tokens", lambda **kwargs: None)

    resp = client.post(
        "/auth/strava/callback",
        json={"code": "abc", "scope": "read,activity:read_all"},
    )
    assert resp.status_code == 200
