from tests.conftest import post_json, reset_body

def rel(client, package, version, day, token="feed-tok", idem=None):
    return post_json(client, "/releases", {"package":package,"version":version,"day":day}, token=token, idem=idem or f"rel-{package}-{version}-{day}")
def adv(client, advisory_id, package, ranges, severity, likelihood, day, token="feed-tok", idem=None):
    return post_json(client, "/advisories", {"advisory_id":advisory_id,"package":package,"ranges":ranges,"severity":severity,"likelihood":likelihood,"day":day}, token=token, idem=idem or f"adv-{advisory_id}-{day}")
def scan(client, dep, packages, day, token="scan-tok", idem=None):
    return post_json(client, f"/deployments/{dep}/scans", {"day":day,"packages":packages}, token=token, idem=idem or f"scan-{dep}-{day}")


def test_plan_idempotency_and_already_planned(app_client):
    app_client.post("/_test/reset", json=reset_body())
    rel(app_client,"libz","1.0.0",0)
    rel(app_client,"libz","1.2.0",0, idem="r2")
    adv(app_client,"A1","libz",[{"introduced":"1.0.0","fixed":"1.2.0"}],75,120,0)
    scan(app_client,"d1",[{"package":"libz","version":"1.0.0"}],0)
    p1 = post_json(app_client, "/plans", {"day":0,"slots":1}, token="ops-tok", idem="p1")
    assert p1.status_code == 201
    p2 = post_json(app_client, "/plans", {"day":0,"slots":1}, token="ops-tok", idem="p1")
    assert p2.status_code == 201
    assert p2.json() == p1.json()
    p3 = post_json(app_client, "/plans", {"day":0,"slots":2}, token="ops-tok", idem="p3")
    assert p3.status_code == 409
    assert p3.json()["error"]["code"] == "idempotency_key_reuse" or p3.json()["error"]["code"] == "already_planned"
    # different key same day but different body -> key differs so already_planned
    p4 = post_json(app_client, "/plans", {"day":0,"slots":2}, token="ops-tok", idem="p4")
    assert p4.status_code == 409
    assert p4.json()["error"]["code"] == "already_planned"


def test_export_import_includes_domain_state(app_client):
    app_client.post("/_test/reset", json=reset_body())
    rel(app_client,"libz","1.0.0",0)
    adv(app_client,"A1","libz",[{"introduced":"1.0.0","fixed":"1.2.0"}],75,120,0)
    scan(app_client,"d1",[{"package":"libz","version":"1.0.0"}],0)
    doc = app_client.get("/_test/export").json()
    assert "releases" in doc and doc["releases"]
    assert "advisories" in doc and doc["advisories"]
    assert "exposures" in doc
    app_client.post("/_test/reset", json=reset_body(feed="f2",scanner="s2",ops="o2"))
    r = app_client.post("/_test/import", json=doc)
    assert r.status_code == 204
    g = app_client.get("/advisories/A1", headers={"Authorization":"Bearer ops-tok"})
    assert g.status_code == 200


def test_stale_time_replay_returns_original(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r1 = post_json(app_client, "/releases", {"package":"libz","version":"1.0.0","day":5}, token="feed-tok", idem="r1")
    assert r1.status_code == 201
    # advance day
    post_json(app_client, "/releases", {"package":"libz","version":"1.1.0","day":6}, token="feed-tok", idem="r2")
    # replay original
    r3 = post_json(app_client, "/releases", {"package":"libz","version":"1.0.0","day":5}, token="feed-tok", idem="r1")
    assert r3.status_code == 201
    assert r3.json() == r1.json()
