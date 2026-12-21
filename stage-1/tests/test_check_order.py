from tests.conftest import post_json, reset_body, auth

def test_malformed_json_after_bad_auth_is_401(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = app_client.post("/tokens", data="{", headers={"Authorization":"Bearer nope","Content-Type":"application/json","Idempotency-Key":"k"})
    assert r.status_code == 401

def test_malformed_json_after_forbidden_is_403(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = app_client.post("/tokens", data="{", headers={"Authorization":"Bearer feed-tok","Content-Type":"application/json","Idempotency-Key":"k"})
    assert r.status_code == 403
from tests.conftest import post_json, reset_body

def test_scan_unknown_path_before_body_404(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = app_client.post("/deployments/nope/scans", data="{", headers={"Authorization":"Bearer scan-tok","Content-Type":"application/json","Idempotency-Key":"k"})
    assert r.status_code == 404

def test_scan_bad_role_before_body_403(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = app_client.post("/deployments/d1/scans", data="{", headers={"Authorization":"Bearer ops-tok","Content-Type":"application/json","Idempotency-Key":"k"})
    assert r.status_code == 403

def test_scan_no_auth_before_body_401(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = app_client.post("/deployments/d1/scans", data="{", headers={"Content-Type":"application/json","Idempotency-Key":"k"})
    assert r.status_code == 401
