import json
import os
import tempfile
import pytest
from fastapi.testclient import TestClient

# ensure data path isolated per test
@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    db = tmp_path / "state.json"
    monkeypatch.setenv("DATA_PATH", str(db))
    # reload modules to pick up fresh store
    import importlib, sys
    for m in list(sys.modules):
        if m.startswith("app."):
            del sys.modules[m]
    from app.main import app
    with TestClient(app) as c:
        yield c


def reset_body(feed="feed-tok", scanner="scan-tok", ops="ops-tok", teams=None, deployments=None):
    return {
        "teams": teams if teams is not None else [{"team_id": "t1", "token": "team-tok"}],
        "deployments": deployments if deployments is not None else [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]}
        ],
        "feed_token": feed,
        "scanner_token": scanner,
        "ops_token": ops,
    }


def auth(tok):
    return {"Authorization": f"Bearer {tok}"}


def post_json(client, url, body, token=None, idem=None, extra_headers=None):
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if idem is not None:
        headers["Idempotency-Key"] = idem
    if extra_headers:
        headers.update(extra_headers)
    return client.post(url, json=body, headers=headers)
