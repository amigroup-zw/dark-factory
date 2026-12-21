from tests.conftest import post_json, reset_body, auth

def rel(client, package, version, day, token="feed-tok", idem=None, ecosystem=None):
    body = {"package":package,"version":version,"day":day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    return post_json(client, "/releases", body, token=token, idem=idem or f"rel-{ecosystem}-{package}-{version}-{day}")

def adv(client, advisory_id, package, ranges, severity, likelihood, day, token="feed-tok", idem=None, ecosystem=None):
    body = {"advisory_id":advisory_id,"package":package,"ranges":ranges,"severity":severity,"likelihood":likelihood,"day":day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    return post_json(client, "/advisories", body, token=token, idem=idem or f"adv-{advisory_id}-{day}")

def scan(client, dep, packages, day, token="scan-tok", idem=None):
    return post_json(client, f"/deployments/{dep}/scans", {"day":day,"packages":packages}, token=token, idem=idem or f"scan-{dep}-{day}")


def test_ecosystem_defaults_and_isolation(app_client):
    app_client.post("/_test/reset", json=reset_body())
    # plain release default
    r = rel(app_client, "libz", "1.0.0", 0, idem="p1")
    assert r.status_code == 201
    assert r.json()["release"]["ecosystem"] == "plain"
    # same name different ecosystem
    r2 = rel(app_client, "libz", "1.0.0", 0, ecosystem="wren", idem="w1")
    assert r2.status_code == 201
    assert r2.json()["release"]["ecosystem"] == "wren"
    # scan can include both
    s = scan(app_client, "d1", [
        {"ecosystem":"wren","package":"libz","version":"1.0.0"},
        {"package":"libz","version":"1.0.0"}
    ], 1)
    assert s.status_code == 200
    pkgs = s.json()["deployment"]["packages"]
    assert pkgs == [
        {"ecosystem":"plain","package":"libz","version":"1.0.0"},
        {"ecosystem":"wren","package":"libz","version":"1.0.0"},
    ]


def test_unknown_ecosystem_rejected(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = post_json(app_client, "/releases", {"ecosystem":"nope","package":"libz","version":"1.0.0","day":0}, token="feed-tok", idem="bad-eco")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_failed"


def test_wren_version_order_and_same_version(app_client):
    app_client.post("/_test/reset", json=reset_body())
    # 1.4.0-rc.2 is older than 1.4.0
    assert rel(app_client,"pkg","1.4.0-rc.2",0,ecosystem="wren", idem="wrc").status_code == 201
    assert rel(app_client,"pkg","1.4.0",0,ecosystem="wren", idem="wfinal").status_code == 201
    # older after newer rejected
    r = rel(app_client,"pkg","1.4.0-rc.1",0,ecosystem="wren", idem="wold")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "newer_version_exists"
    # same version (build metadata ignored) duplicate
    r2 = rel(app_client,"pkg","1.4.0+exp.7",0,ecosystem="wren", idem="wbuild")
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "already_released"


def test_heron_version_order(app_client):
    app_client.post("/_test/reset", json=reset_body())
    assert rel(app_client,"pkg","1.0",0,ecosystem="heron", idem="h1").status_code == 201
    assert rel(app_client,"pkg","1!0.3",0,ecosystem="heron", idem="h2").status_code == 201
    # older (no epoch) after epoch version rejected
    r = rel(app_client,"pkg","2.0",0,ecosystem="heron", idem="h3")
    assert r.status_code == 409


def test_crane_version_order(app_client):
    app_client.post("/_test/reset", json=reset_body())
    assert rel(app_client,"pkg","1.2",0,ecosystem="crane", idem="c1").status_code == 201
    assert rel(app_client,"pkg","1.10",0,ecosystem="crane", idem="c2").status_code == 201
    # 1.2 is not newer than 1.10
    r = rel(app_client,"pkg","1.3",0,ecosystem="crane", idem="c3")
    assert r.status_code == 409


def test_exposures_ecosystem_filter(app_client):
    app_client.post("/_test/reset", json=reset_body())
    rel(app_client,"libz","1.0.0",0,ecosystem="plain", idem="rp")
    rel(app_client,"libz","1.0.0",0,ecosystem="wren", idem="rw")
    scan(app_client,"d1",[{"ecosystem":"plain","package":"libz","version":"1.0.0"},{"ecosystem":"wren","package":"libz","version":"1.0.0"}],1)
    adv(app_client,"A1","libz",[{"introduced":"1.0.0","fixed":"2.0.0"}],50,1,1, ecosystem="plain", idem="ap")
    adv(app_client,"A2","libz",[{"introduced":"1.0.0","fixed":"2.0.0"}],50,1,1, ecosystem="wren", idem="aw")
    allr = app_client.get("/exposures", headers=auth("ops-tok"))
    assert len(allr.json()["exposures"]) == 2
    wr = app_client.get("/exposures?ecosystem=wren", headers=auth("ops-tok"))
    assert wr.status_code == 200
    exps = wr.json()["exposures"]
    assert len(exps) == 1
    assert exps[0]["ecosystem"] == "wren"
    assert exps[0]["advisory_id"] == "A2"
    bad = app_client.get("/exposures?ecosystem=nope", headers=auth("ops-tok"))
    assert bad.status_code == 422


def test_plan_slot_sharing_non_plain(app_client):
    # 2 deployments both exposed to same heron advisory, one slot should upgrade both? spec: upgrades of one wren/heron/crane package to same version take 1 slot across deployments
    app_client.post("/_test/reset", json=reset_body(deployments=[
        {"deployment_id":"d1","team_id":"t1","criticality":3,"windows":[0]},
        {"deployment_id":"d2","team_id":"t1","criticality":3,"windows":[0]},
    ]))
    rel(app_client,"libz","1.0",0,ecosystem="heron", idem="h10")
    rel(app_client,"libz","2.0",0,ecosystem="heron", idem="h20")
    adv(app_client,"A1","libz",[{"introduced":"1.0","fixed":"2.0"}],90,0,0,ecosystem="heron")
    scan(app_client,"d1",[{"ecosystem":"heron","package":"libz","version":"1.0"}],0, idem="s1")
    scan(app_client,"d2",[{"ecosystem":"heron","package":"libz","version":"1.0"}],0, idem="s2")
    p = post_json(app_client, "/plans", {"day":0,"slots":1}, token="ops-tok", idem="plan1")
    assert p.status_code == 201
    ups = p.json()["plan"]["upgrades"]
    assert len(ups) == 2
    assert all(u["ecosystem"]=="heron" and u["package"]=="libz" and u["version"]=="2.0" for u in ups)
    assert {u["deployment_id"] for u in ups} == {"d1","d2"}


def test_plain_upgrades_take_own_slots(app_client):
    app_client.post("/_test/reset", json=reset_body(deployments=[
        {"deployment_id":"d1","team_id":"t1","criticality":3,"windows":[0]},
        {"deployment_id":"d2","team_id":"t1","criticality":3,"windows":[0]},
    ]))
    rel(app_client,"libz","1.0.0",0,idem="p10")
    rel(app_client,"libz","2.0.0",0,idem="p20")
    adv(app_client,"A1","libz",[{"introduced":"1.0.0","fixed":"2.0.0"}],90,0,0)
    scan(app_client,"d1",[{"package":"libz","version":"1.0.0"}],0, idem="s1")
    scan(app_client,"d2",[{"package":"libz","version":"1.0.0"}],0, idem="s2")
    p = post_json(app_client, "/plans", {"day":0,"slots":1}, token="ops-tok", idem="plan1")
    assert p.status_code == 201
    ups = p.json()["plan"]["upgrades"]
    assert len(ups) == 1


def test_yank_blocks_plan_but_scan_ok(app_client):
    app_client.post("/_test/reset", json=reset_body())
    rel(app_client,"libz","1.0.0",0,ecosystem="heron", idem="h10")
    rel(app_client,"libz","2.0",0,ecosystem="heron", idem="h20")
    y = post_json(app_client, "/yanks", {"ecosystem":"heron","package":"libz","version":"2.0","day":1}, token="feed-tok", idem="y1")
    assert y.status_code == 200
    assert y.json()["yank"]["version"] == "2.0"
    # scan may still report yanked release
    s = scan(app_client,"d1",[{"ecosystem":"heron","package":"libz","version":"2.0"}],1)
    assert s.status_code == 200
    # new advisory makes 2.0 exposed; plan cannot use yanked 2.0 (and no other release)
    adv(app_client,"A1","libz",[{"introduced":"2.0","fixed":"3.0"}],90,0,1,ecosystem="heron")
    # need exposure: scan already at 2.0; advisory published day 1 recomputes
    p = post_json(app_client, "/plans", {"day":7,"slots":5}, token="ops-tok", idem="plan1")
    assert p.status_code == 201
    assert p.json()["plan"]["upgrades"] == []


def test_freeze_blocks_upgrades(app_client):
    app_client.post("/_test/reset", json=reset_body())
    rel(app_client,"libz","1.0.0",0, idem="r1")
    rel(app_client,"libz","2.0.0",0, idem="r2")
    adv(app_client,"A1","libz",[{"introduced":"1.0.0","fixed":"2.0.0"}],90,0,0)
    scan(app_client,"d1",[{"package":"libz","version":"1.0.0"}],0)
    fr = post_json(app_client, "/freezes", {"deployment_id":"d1","from":7,"until":9,"day":1}, token="ops-tok", idem="f1")
    assert fr.status_code == 201
    p = post_json(app_client, "/plans", {"day":7,"slots":5}, token="ops-tok", idem="plan1")
    assert p.status_code == 201
    assert p.json()["plan"]["upgrades"] == []


def test_import_stage1_export(app_client):
    # stage-1 style doc (no ecosystem fields, version 1)
    doc = {
        "version": 1,
        "highest_day": 4,
        "teams": {"t1": {"team_id":"t1","token":"team-tok"}},
        "deployments": {"d1": {"deployment_id":"d1","team_id":"t1","criticality":3,"windows":[0,3],"packages":[{"package":"libz","version":"1.0.0"}],"last_scan_day":4}},
        "feed_token":"feed-tok","scanner_token":"scan-tok","ops_token":"ops-tok",
        "tokens_ever":["feed-tok","scan-tok","ops-tok","team-tok"],
        "idempotency": {},
        "releases": {"libz@1.0.0": {"package":"libz","version":"1.0.0","day":0}},
        "advisories": {"A1": {"advisory_id":"A1","package":"libz","ranges":[{"introduced":"1.0.0","fixed":"2.0.0"}],"severity":75,"likelihood":120,"published_day":3,"exploited_day":None}},
        "scans": {},
        "plans": {},
        "exposures": {"d1|A1|4": {"exposure_id":"d1|A1|4","deployment_id":"d1","advisory_id":"A1","package":"libz","version":"1.0.0","opened_day":4,"fix_by":34,"exploited":False,"closed_day":None}},
        "deployment_changes": {},
    }
    r = app_client.post("/_test/import", json=doc)
    assert r.status_code == 204
    g = app_client.get("/deployments/d1", headers=auth("ops-tok"))
    assert g.status_code == 200
    dep = g.json()["deployment"]
    assert dep["packages"] == [{"ecosystem":"plain","package":"libz","version":"1.0.0"}]
    ex = app_client.get("/exposures", headers=auth("ops-tok"))
    assert ex.status_code == 200
    assert ex.json()["exposures"][0]["ecosystem"] == "plain"


def test_dashboard_served(app_client):
    app_client.post("/_test/reset", json=reset_body())
    r = app_client.get("/dashboard")
    assert r.status_code == 200
    assert 'data-testid="dashboard-token"' in r.text
    assert 'data-testid="dashboard-open"' in r.text
    assert 'data-testid="dashboard-refresh"' in r.text
    assert 'data-testid="dashboard-error"' in r.text
    assert 'data-testid="summary-day"' in r.text
    assert 'data-testid="exposures-ecosystem"' in r.text
    assert 'data-testid="exposures"' in r.text
