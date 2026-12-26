import pytest
from fastapi.testclient import TestClient

from api.src.core.config import settings
from server_addons import main
from server_addons import router as addons

KEY = "test-key"
FORK_ROUTES = ("save-combined", "sync-from-minio", "reload")
BLEND = {"voices": ["pf_dora", "pm_alex"], "name": "blend"}


@pytest.fixture
def app_client(manager, monkeypatch):
    """The real fork app; without `with`, its lifespan (model warmup) never runs."""
    calls = []

    def fake_sync(target):
        calls.append("sync")
        return {"synced": [], "skipped": [], "errors": []}

    monkeypatch.setattr(addons, "sync_voicepacks", fake_sync)
    client = TestClient(main.app)
    client.sync_calls = calls
    return client


@pytest.mark.parametrize("route", FORK_ROUTES)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": KEY},
        {"Authorization": "Bearer "},
        {"X-API-Key": "wrong"},
    ],
)
def test_fork_route_rejects_missing_or_wrong_key(
    app_client, voices_dir, monkeypatch, route, headers
):
    monkeypatch.setattr(settings, "api_keys", [KEY])

    response = app_client.post(f"/v1/voices/{route}", json=BLEND, headers=headers)

    assert response.status_code == 401
    assert response.json()["detail"]["error"] == "unauthorized"
    assert not (voices_dir / "blend.pt").exists()
    assert app_client.sync_calls == []


@pytest.mark.parametrize("route", FORK_ROUTES)
@pytest.mark.parametrize(
    "headers",
    [{"Authorization": f"Bearer {KEY}"}, {"xi-api-key": KEY}, {"X-API-Key": KEY}],
)
def test_fork_route_accepts_valid_key(app_client, monkeypatch, route, headers):
    monkeypatch.setattr(settings, "api_keys", ["other", KEY])

    response = app_client.post(f"/v1/voices/{route}", json=BLEND, headers=headers)

    assert response.status_code == 200


@pytest.mark.parametrize("route", FORK_ROUTES)
def test_fork_route_is_open_without_configured_keys(app_client, monkeypatch, route):
    monkeypatch.setattr(settings, "api_keys", [])

    assert app_client.post(f"/v1/voices/{route}", json=BLEND).status_code == 200
