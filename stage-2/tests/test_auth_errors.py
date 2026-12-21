from tests.conftest import post_json, reset_body

def test_auth_missing_token_401(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = post_json(app_client, "/tokens", {"role": "feed", "token": "x", "day": 0}, token=None, idem="k1")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthenticated"


def test_auth_unknown_token_401(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = post_json(app_client, "/tokens", {"role": "feed", "token": "x", "day": 0}, token="nope", idem="k1")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthenticated"


def test_forbidden_403(app_client):
    app_client.post("/_test/reset", json=reset_body())
    # feed token cannot call /tokens (ops only)
    r = post_json(app_client, "/tokens", {"role": "feed", "token": "x", "day": 0}, token="feed-tok", idem="k1")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "forbidden"


def test_unknown_path_404(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = app_client.get("/nope")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_error_shape(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = app_client.get("/nope")
    body = r.json()
    assert set(body.keys()) == {"error"}
    assert set(body["error"].keys()) == {"code", "message"}
    assert isinstance(body["error"]["code"], str)
    assert isinstance(body["error"]["message"], str)


def test_malformed_json_422(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = app_client.post("/_test/reset", data="{", headers={"Content-Type":"application/json"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_failed"


def test_unknown_field_422(app_client):
    app_client.post("/_test/reset", json=reset_body())
    b = reset_body()
    b["oops"] = True
    r = app_client.post("/_test/reset", json=b)
    assert r.status_code == 422


def test_health_needs_no_auth(app_client):
    # no reset needed
    r = app_client.get("/health")
    assert r.status_code == 200
