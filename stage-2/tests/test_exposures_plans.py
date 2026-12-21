from tests.conftest import post_json, reset_body

def rel(client, package, version, day, token="feed-tok", idem=None):
    return post_json(client, "/releases", {"package":package,"version":version,"day":day}, token=token, idem=idem or f"rel-{package}-{version}-{day}")
def adv(client, advisory_id, package, ranges, severity, likelihood, day, token="feed-tok", idem=None):
    return post_json(client, "/advisories", {"advisory_id":advisory_id,"package":package,"ranges":ranges,"severity":severity,"likelihood":likelihood,"day":day}, token=token, idem=idem or f"adv-{advisory_id}-{day}")
def scan(client, dep, packages, day, token="scan-tok", idem=None):
    return post_json(client, f"/deployments/{dep}/scans", {"day":day,"packages":packages}, token=token, idem=idem or f"scan-{dep}-{day}")


def test_exposure_lifecycle_and_plan_summary(app_client):
    app_client.post("/_test/reset", json=reset_body())
    rel(app_client,"libz","1.0.0",0)
    rel(app_client,"libz","1.2.0",0, idem="r2")
    # advisory published at day 3
    r = adv(app_client,"A1","libz",[{"introduced":"1.0.0","fixed":"1.2.0"}],75,120,3)
    assert r.status_code == 201
    # scan at day 4 creates exposure
    scan(app_client,"d1",[{"package":"libz","version":"1.0.0"}],4)
    ex = app_client.get("/exposures", headers={"Authorization":"Bearer ops-tok"})
    assert ex.status_code == 200
    data = ex.json()
    assert data["has_more"] is False
    assert len(data["exposures"]) == 1
    e = data["exposures"][0]
    assert e["deployment_id"] == "d1"
    assert e["advisory_id"] == "A1"
    assert e["ecosystem"] == "plain"
    assert e["opened_day"] == 4
    assert e["fix_by"] == 4 + 30
    assert e["exploited"] is False

    # plan for day 7 (window includes 0,3 -> 7%7==0 yes)
    p = post_json(app_client, "/plans", {"day":7,"slots":12}, token="ops-tok", idem="plan7")
    assert p.status_code == 201
    plan = p.json()["plan"]
    assert plan["day"] == 7
    assert plan["slots"] == 12
    assert {"deployment_id":"d1","ecosystem":"plain","package":"libz","version":"1.2.0"} in plan["upgrades"]

    # summary
    s = app_client.get("/summary", headers={"Authorization":"Bearer ops-tok"})
    assert s.status_code == 200
    sm = s.json()
    assert sm["open_exposures"] == 1
    assert sm["exploited_open"] == 0


def test_exposure_team_visibility(app_client):
    app_client.post("/_test/reset", json=reset_body(teams=[{"team_id":"t1","token":"t1tok"},{"team_id":"t2","token":"t2tok"}], deployments=[{"deployment_id":"d1","team_id":"t1","criticality":3,"windows":[0]},{"deployment_id":"d2","team_id":"t2","criticality":1,"windows":[0]}]))
    rel(app_client,"libz","1.0.0",0)
    scan(app_client,"d1",[{"package":"libz","version":"1.0.0"}],0, idem="s1")
    scan(app_client,"d2",[{"package":"libz","version":"1.0.0"}],0, idem="s2")
    adv(app_client,"A1","libz",[{"introduced":"1.0.0","fixed":"2.0.0"}],50,1,0)
    r1 = app_client.get("/exposures", headers={"Authorization":"Bearer t1tok"})
    assert len(r1.json()["exposures"]) == 1
    assert r1.json()["exposures"][0]["deployment_id"] == "d1"
    r2 = app_client.get("/exposures", headers={"Authorization":"Bearer ops-tok"})
    assert len(r2.json()["exposures"]) == 2
