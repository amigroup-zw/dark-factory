from tests.conftest import post_json, reset_body
import json, importlib, sys
from fastapi.testclient import TestClient

def test_export_import_round_trip(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r1 = post_json(app_client, "/tokens", {"role":"feed","token":"feed2","day":3}, token="ops-tok", idem="k1")
    assert r1.status_code == 200
    exported = app_client.get("/_test/export")
    assert exported.status_code == 200
    doc = exported.json()
    # reset to different state
    app_client.post("/_test/reset", json=reset_body(feed="other-feed", scanner="other-scan", ops="other-ops"))
    # import old
    r = app_client.post("/_test/import", json=doc)
    assert r.status_code == 204
    # old ops token should work again
    r2 = post_json(app_client, "/tokens", {"role":"scanner","token":"scan2","day":3}, token="ops-tok", idem="k2")
    assert r2.status_code == 200
    # idempotency replay preserved
    r3 = post_json(app_client, "/tokens", {"role":"feed","token":"feed2","day":3}, token="ops-tok", idem="k1")
    assert r3.status_code == 200
    assert r3.json() == r1.json()
    # other-ops should not work
    r4 = post_json(app_client, "/tokens", {"role":"scanner","token":"scan3","day":3}, token="other-ops", idem="k3")
    assert r4.status_code == 401


def test_import_invalid_document_422_no_change(app_client):
    app_client.post("/_test/reset", json=reset_body())
    # make a known state
    post_json(app_client, "/tokens", {"role":"feed","token":"feed2","day":1}, token="ops-tok", idem="k1")
    bad = {"nope": True}
    r = app_client.post("/_test/import", json=bad)
    assert r.status_code == 422
    # state unchanged
    r2 = post_json(app_client, "/tokens", {"role":"scanner","token":"scan2","day":1}, token="ops-tok", idem="k2")
    assert r2.status_code == 200


def test_import_foreign_document_422(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = app_client.post("/_test/import", json={"version": 99, "highest_day":0,"teams":{},"deployments":{},"feed_token":"f","scanner_token":"s","ops_token":"o","tokens_ever":[],"idempotency":{},"releases":{},"advisories":{},"scans":{},"plans":{},"exposures":{}})
    assert r.status_code == 422


def test_restart_persists_state(tmp_path, monkeypatch):
    db = tmp_path / "state.json"
    monkeypatch.setenv("DATA_PATH", str(db))
    for m in list(sys.modules):
        if m.startswith("app."):
            del sys.modules[m]
    from app.main import app
    with TestClient(app) as c:
        assert c.post("/_test/reset", json=reset_body()).status_code == 204
        r = post_json(c, "/tokens", {"role":"feed","token":"feed2","day":7}, token="ops-tok", idem="k1")
        assert r.status_code == 200
    # simulate restart: reload modules
    for m in list(sys.modules):
        if m.startswith("app."):
            del sys.modules[m]
    from app.main import app as app2
    with TestClient(app2) as c2:
        # old rotated token should be unknown, new should be active
        r2 = post_json(c2, "/tokens", {"role":"scanner","token":"scan2","day":7}, token="feed2", idem="k2")
        assert r2.status_code == 403  # authenticated as feed but forbidden
        # idempotency replay survives restart
        r3 = post_json(c2, "/tokens", {"role":"feed","token":"feed2","day":7}, token="ops-tok", idem="k1")
        assert r3.status_code == 200
        assert r3.json() == r.json()
        # stale_time preserved
        r4 = post_json(c2, "/tokens", {"role":"scanner","token":"scan2","day":6}, token="ops-tok", idem="k3")
        assert r4.status_code == 409
        assert r4.json()["error"]["code"] == "stale_time"
