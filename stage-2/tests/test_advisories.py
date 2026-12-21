from tests.conftest import post_json, reset_body

def rel(client, package, version, day, token="feed-tok", idem=None):
    return post_json(client, "/releases", {"package":package,"version":version,"day":day}, token=token, idem=idem or f"rel-{package}-{version}-{day}")
def adv(client, advisory_id, package, ranges, severity, likelihood, day, token="feed-tok", idem=None):
    return post_json(client, "/advisories", {"advisory_id":advisory_id,"package":package,"ranges":ranges,"severity":severity,"likelihood":likelihood,"day":day}, token=token, idem=idem or f"adv-{advisory_id}-{day}")
def scan(client, dep, packages, day, token="scan-tok", idem=None):
    return post_json(client, f"/deployments/{dep}/scans", {"day":day,"packages":packages}, token=token, idem=idem or f"scan-{dep}-{day}")


def test_advisory_create_get_exploit(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = adv(app_client, "A1", "libz", [{"introduced":"1.0.0","fixed":"1.2.0"}], 75, 120, 3)
    assert r.status_code == 201
    assert r.json()["advisory"]["exploited_day"] is None
    g = app_client.get("/advisories/A1", headers={"Authorization":"Bearer ops-tok"})
    assert g.status_code == 200
    assert g.json()["advisory"]["advisory_id"] == "A1"
    e = post_json(app_client, "/advisories/A1/exploited", {"day":9}, token="feed-tok", idem="ex1")
    assert e.status_code == 200
    assert e.json()["advisory"]["exploited_day"] == 9
    e2 = post_json(app_client, "/advisories/A1/exploited", {"day":9}, token="feed-tok", idem="ex2")
    assert e2.status_code == 409
    assert e2.json()["error"]["code"] == "already_exploited"


def test_advisory_validation(app_client):
    app_client.post("/_test/reset", json=reset_body())
    # bad range count
    r = adv(app_client, "A2", "libz", [], 10, 10, 0, idem="a2")
    assert r.status_code == 422
    # bad severity
    r = adv(app_client, "A3", "libz", [{"introduced":None,"fixed":"1.0.0"}], 101, 10, 0, idem="a3")
    assert r.status_code == 422
    # unknown field
    body = {"advisory_id":"A4","package":"libz","ranges":[{"introduced":None,"fixed":"1.0.0"}],"severity":1,"likelihood":1,"day":0,"x":1}
    r = post_json(app_client, "/advisories", body, token="feed-tok", idem="a4")
    assert r.status_code == 422


def test_advisory_unknown_get_404_and_forbidden(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = app_client.get("/advisories/nope", headers={"Authorization":"Bearer ops-tok"})
    assert r.status_code == 404
    r = app_client.get("/advisories/nope", headers={"Authorization":"Bearer feed-tok"})
    assert r.status_code == 403
