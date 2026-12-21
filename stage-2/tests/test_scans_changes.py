from tests.conftest import post_json, reset_body

def rel(client, package, version, day, token="feed-tok", idem=None):
    return post_json(client, "/releases", {"package":package,"version":version,"day":day}, token=token, idem=idem or f"rel-{package}-{version}-{day}")
def adv(client, advisory_id, package, ranges, severity, likelihood, day, token="feed-tok", idem=None):
    return post_json(client, "/advisories", {"advisory_id":advisory_id,"package":package,"ranges":ranges,"severity":severity,"likelihood":likelihood,"day":day}, token=token, idem=idem or f"adv-{advisory_id}-{day}")
def scan(client, dep, packages, day, token="scan-tok", idem=None):
    return post_json(client, f"/deployments/{dep}/scans", {"day":day,"packages":packages}, token=token, idem=idem or f"scan-{dep}-{day}")


def test_scan_and_get_deployment(app_client):
    app_client.post("/_test/reset", json=reset_body())
    rel(app_client,"libz","1.0.0",0)
    r = scan(app_client,"d1",[{"package":"libz","version":"1.0.0"}],4)
    assert r.status_code == 200
    assert r.json()["deployment"]["last_scan_day"] == 4
    g = app_client.get("/deployments/d1", headers={"Authorization":"Bearer ops-tok"})
    assert g.status_code == 200
    dep = g.json()["deployment"]
    assert dep["packages"] == [{"ecosystem":"plain","package":"libz","version":"1.0.0"}]
    assert dep["last_scan_day"] == 4


def test_scan_unknown_release_409(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = scan(app_client,"d1",[{"package":"libz","version":"1.0.0"}],1)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "unknown_release"


def test_scan_duplicate_package_422(app_client):
    app_client.post("/_test/reset", json=reset_body())
    rel(app_client,"libz","1.0.0",0)
    r = scan(app_client,"d1",[{"package":"libz","version":"1.0.0"},{"package":"libz","version":"1.0.0"}],1, idem="dup")
    assert r.status_code == 422


def test_get_deployment_team_own_only(app_client):
    app_client.post("/_test/reset", json=reset_body(teams=[{"team_id":"t1","token":"t1tok"},{"team_id":"t2","token":"t2tok"}], deployments=[{"deployment_id":"d1","team_id":"t1","criticality":3,"windows":[0]},{"deployment_id":"d2","team_id":"t2","criticality":1,"windows":[1]}]))
    assert app_client.get("/deployments/d1", headers={"Authorization":"Bearer t1tok"}).status_code == 200
    r = app_client.get("/deployments/d2", headers={"Authorization":"Bearer t1tok"})
    assert r.status_code == 404


def test_change_deployment(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = post_json(app_client, "/deployments/d1/changes", {"day":20,"criticality":5,"windows":[1,4]}, token="ops-tok", idem="ch1")
    assert r.status_code == 200
    dep = r.json()["deployment"]
    assert dep["criticality"] == 5
    assert dep["windows"] == [1,4]
