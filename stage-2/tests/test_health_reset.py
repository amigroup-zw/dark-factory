from tests.conftest import post_json, reset_body, auth

def test_health(app_client):
    r = app_client.get("/health")
    assert r.status_code == 200


def test_reset_returns_204_and_clears_state(app_client):
    r = app_client.post("/_test/reset", json=reset_body())
    assert r.status_code == 204

def test_reset_invalid_body_422_and_no_change(app_client):
    # first reset to known state
    r = app_client.post("/_test/reset", json=reset_body(ops="ops1"))
    assert r.status_code == 204
    # bad reset
    bad = reset_body(ops="ops2")
    bad["extra"] = 1
    r2 = app_client.post("/_test/reset", json=bad)
    assert r2.status_code == 422
    assert r2.json()["error"]["code"] == "validation_failed"
    # old token still works (state not changed) - use /tokens which requires auth
    r3 = post_json(app_client, "/tokens", {"role": "feed", "token": "feed-new", "day": 0}, token="ops1", idem="k1")
    assert r3.status_code == 200
    # new ops2 should not work
    r4 = post_json(app_client, "/tokens", {"role": "feed", "token": "feed-new2", "day": 0}, token="ops2", idem="k2")
    assert r4.status_code == 401


def test_reset_rejects_duplicate_tokens(app_client):
    b = reset_body(feed="same", scanner="same")
    r = app_client.post("/_test/reset", json=b)
    assert r.status_code == 422

def test_reset_rejects_unknown_deployment_team(app_client):
    b = reset_body(deployments=[{"deployment_id":"d1","team_id":"nope","criticality":1,"windows":[0]}])
    r = app_client.post("/_test/reset", json=b)
    assert r.status_code == 422

def test_reset_rejects_bad_windows(app_client):
    b = reset_body(deployments=[{"deployment_id":"d1","team_id":"t1","criticality":1,"windows":[0,0]}])
    r = app_client.post("/_test/reset", json=b)
    assert r.status_code == 422
    b = reset_body(deployments=[{"deployment_id":"d1","team_id":"t1","criticality":1,"windows":[7]}])
    r = app_client.post("/_test/reset", json=b)
    assert r.status_code == 422
    b = reset_body(deployments=[{"deployment_id":"d1","team_id":"t1","criticality":1,"windows":[]}])
    r = app_client.post("/_test/reset", json=b)
    assert r.status_code == 422

def test_reset_rejects_bad_criticality(app_client):
    b = reset_body(deployments=[{"deployment_id":"d1","team_id":"t1","criticality":0,"windows":[1]}])
    r = app_client.post("/_test/reset", json=b)
    assert r.status_code == 422
    b = reset_body(deployments=[{"deployment_id":"d1","team_id":"t1","criticality":6,"windows":[1]}])
    r = app_client.post("/_test/reset", json=b)
    assert r.status_code == 422

def test_reset_rejects_bad_ids(app_client):
    b = reset_body(teams=[{"team_id":"bad space","token":"t"}])
    r = app_client.post("/_test/reset", json=b)
    assert r.status_code == 422
