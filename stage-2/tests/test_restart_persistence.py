from tests.conftest import post_json, reset_body
import json, sys
from fastapi.testclient import TestClient

def test_idempotency_replay_after_restart(tmp_path, monkeypatch):
    db = tmp_path / "state.json"
    monkeypatch.setenv("DATA_PATH", str(db))
    for m in list(sys.modules):
        if m.startswith("app."):
            del sys.modules[m]
    from app.main import app
    with TestClient(app) as c:
        c.post("/_test/reset", json=reset_body())
        r1 = post_json(c, "/tokens", {"role":"feed","token":"feed2","day":2}, token="ops-tok", idem="persist")
        assert r1.status_code == 200
    for m in list(sys.modules):
        if m.startswith("app."):
            del sys.modules[m]
    from app.main import app as app2
    with TestClient(app2) as c2:
        r2 = post_json(c2, "/tokens", {"role":"feed","token":"feed2","day":2}, token="ops-tok", idem="persist")
        assert r2.status_code == 200
        assert r2.json() == r1.json()
        # and no duplicate state change happened (feed2 already assigned, cannot take again)
        r3 = post_json(c2, "/tokens", {"role":"scanner","token":"feed2","day":2}, token="ops-tok", idem="new")
        assert r3.status_code == 409


def test_import_rejects_bad_token_uniqueness(app_client):
    app_client.post("/_test/reset", json=reset_body())
    doc = app_client.get("/_test/export").json()
    # make duplicate tokens
    doc["feed_token"] = "same"
    doc["scanner_token"] = "same"
    r = app_client.post("/_test/import", json=doc)
    assert r.status_code == 422
