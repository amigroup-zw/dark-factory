from tests.conftest import post_json, reset_body, auth

def rel(client, package, version, day, token="feed-tok", idem=None):
    return post_json(client, "/releases", {"package":package,"version":version,"day":day}, token=token, idem=idem or f"rel-{package}-{version}-{day}")

def adv(client, advisory_id, package, ranges, severity, likelihood, day, token="feed-tok", idem=None):
    return post_json(client, "/advisories", {"advisory_id":advisory_id,"package":package,"ranges":ranges,"severity":severity,"likelihood":likelihood,"day":day}, token=token, idem=idem or f"adv-{advisory_id}-{day}")

def scan(client, dep, packages, day, token="scan-tok", idem=None):
    return post_json(client, f"/deployments/{dep}/scans", {"day":day,"packages":packages}, token=token, idem=idem or f"scan-{dep}-{day}")


def test_release_happy_and_duplicate(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = rel(app_client, "libz", "1.2.0", 0)
    assert r.status_code == 201
    assert r.json() == {"release":{"ecosystem":"plain","package":"libz","version":"1.2.0","day":0}}
    r2 = rel(app_client, "libz", "1.2.0", 0, idem="other")
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "already_released"


def test_release_validation_and_auth(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = post_json(app_client, "/releases", {"package":"Bad","version":"1.0.0","day":0}, token="feed-tok", idem="x")
    assert r.status_code == 422
    r = post_json(app_client, "/releases", {"package":"libz","version":"01.0.0","day":0}, token="feed-tok", idem="x2")
    assert r.status_code == 422
    r = post_json(app_client, "/releases", {"package":"libz","version":"1.0.0","day":0}, token="ops-tok", idem="x3")
    assert r.status_code == 403


def test_release_stale_time(app_client):
    app_client.post("/_test/reset", json=reset_body())
    assert rel(app_client, "libz", "1.0.0", 5).status_code == 201
    r = rel(app_client, "libz", "2.0.0", 4, idem="stale")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "stale_time"
    # no change
    r2 = rel(app_client, "libz", "2.0.0", 5, idem="ok")
    assert r2.status_code == 201
from tests.conftest import post_json, reset_body

def rel(client, package, version, day, token="feed-tok", idem=None):
    return post_json(client, "/releases", {"package":package,"version":version,"day":day}, token=token, idem=idem or f"rel-{package}-{version}-{day}")


def test_release_rejects_older_after_newer(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r1 = rel(app_client, "openssl", "1.0.0", 0, idem="r1")
    assert r1.status_code == 201
    r2 = rel(app_client, "openssl", "2.0.0", 1, idem="r2")
    assert r2.status_code == 201
    r3 = rel(app_client, "openssl", "1.5.0", 3, idem="r3")
    assert r3.status_code == 409
    assert r3.json()["error"]["code"] == "newer_version_exists"
    # same-version duplicate still already_released
    r4 = rel(app_client, "openssl", "2.0.0", 3, idem="r4")
    assert r4.status_code == 409
    assert r4.json()["error"]["code"] == "already_released"
