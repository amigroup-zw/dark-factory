from __future__ import annotations

import copy
from typing import Any

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from .core import (
    ApiError,
    advisory_affects,
    advisory_view,
    body_hash,
    compute_token_index,
    deployment_is_frozen,
    deployment_view,
    empty_state,
    ensure_obj,
    err,
    exposure_view,
    find_release,
    fix_by_days,
    is_int,
    is_yanked,
    normalize_ecosystem,
    parse_version,
    reject_unknown_keys,
    release_view,
    require_day,
    require_nonempty_str,
    same_version,
    validate_ecosystem,
    validate_id,
    validate_name,
    version_key,
    version_str,
)
from .domain import (
    mark_advisory_exploited_on_exposures,
    parse_range,
    recompute_exposures_for_advisory,
    recompute_exposures_for_deployment,
    validate_packages_list,
)
from .store import make_store

app = FastAPI()
store = make_store()


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


@app.exception_handler(ApiError)
async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
    return error_response(exc.status, exc.code, exc.message)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    return error_response(422, "validation_failed", "invalid request")


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    if exc.status_code == 404:
        return error_response(404, "not_found", "not found")
    if exc.status_code == 405:
        return error_response(405, "method_not_allowed", "method not allowed")
    return error_response(exc.status_code, "http_error", str(exc.detail))


@app.exception_handler(Exception)
async def unhandled_handler(_: Request, __: Exception) -> JSONResponse:
    return error_response(500, "internal_error", "internal error")


def get_bearer(auth: str | None) -> str:
    if auth is None or not auth.startswith("Bearer "):
        raise err(401, "unauthenticated", "missing or invalid bearer token")
    token = auth[len("Bearer "):]
    if not token:
        raise err(401, "unauthenticated", "missing or invalid bearer token")
    return token


def auth_caller(state: dict[str, Any], auth: str | None) -> dict[str, Any]:
    token = get_bearer(auth)
    idx = state.get("token_index") or compute_token_index(state)
    caller = idx.get(token)
    if caller is None:
        raise err(401, "unauthenticated", "unknown token")
    return caller


def require_role(caller: dict[str, Any], allowed: set[str]) -> None:
    if caller.get("kind") not in allowed:
        raise err(403, "forbidden", "caller not allowed")


def parse_json_body(raw: bytes) -> Any:
    if raw == b"":
        raise err(422, "validation_failed", "body is required")
    try:
        import json
        return json.loads(raw)
    except Exception:
        raise err(422, "validation_failed", "malformed json body")


def require_idempotency_key(idempotency_key: str | None) -> str:
    if idempotency_key is None or not isinstance(idempotency_key, str) or len(idempotency_key) < 1 or len(idempotency_key) > 200:
        raise err(422, "validation_failed", "Idempotency-Key header required (1-200 chars)")
    return idempotency_key


def check_idempotency(state: dict[str, Any], caller: dict[str, Any], key: str, path: str, body: Any, require_day_check: bool, day_value: int | None) -> tuple[bool, dict[str, Any] | None]:
    caller_id = caller["caller_id"]
    bucket = state.setdefault("idempotency", {}).setdefault(caller_id, {})
    rec = bucket.get(key)
    bh = body_hash(body)
    if rec is not None:
        if rec["path"] != path or rec["body_hash"] != bh:
            raise err(409, "idempotency_key_reuse", "same key used with different body or path")
        return True, rec
    if require_day_check and day_value is not None:
        if day_value < state.get("highest_day", 0):
            status = 409
            resp = {"error": {"code": "stale_time", "message": "day is below highest accepted day"}}
            store_idempotency(state, caller, key, path, body, status, resp)
            return True, {"status": status, "response": resp}
    return False, None


def store_idempotency(state: dict[str, Any], caller: dict[str, Any], key: str, path: str, body: Any, status: int, response_body: Any) -> None:
    caller_id = caller["caller_id"]
    bucket = state.setdefault("idempotency", {}).setdefault(caller_id, {})
    bucket[key] = {
        "key": key,
        "path": path,
        "body_hash": body_hash(body),
        "status": status,
        "response": copy.deepcopy(response_body),
    }


def advance_highest_day(state: dict[str, Any], day: int, status: int) -> None:
    if status in (200, 201):
        if day > state.get("highest_day", 0):
            state["highest_day"] = day


def validate_reset_body(body: Any) -> dict[str, Any]:
    obj = ensure_obj(body)
    reject_unknown_keys(obj, {"teams", "deployments", "feed_token", "scanner_token", "ops_token"})
    teams = obj.get("teams")
    deployments = obj.get("deployments")
    if not isinstance(teams, list) or not isinstance(deployments, list):
        raise err(422, "validation_failed", "teams and deployments must be lists")
    feed_token = require_nonempty_str(obj, "feed_token")
    scanner_token = require_nonempty_str(obj, "scanner_token")
    ops_token = require_nonempty_str(obj, "ops_token")

    seen_ids: set[str] = set()
    seen_tokens: set[str] = set()
    norm_teams = []
    for i, t in enumerate(teams):
        to = ensure_obj(t, f"teams[{i}]")
        reject_unknown_keys(to, {"team_id", "token"}, f"teams[{i}]")
        team_id = validate_id(require_nonempty_str(to, "team_id", f"teams[{i}]"), "team_id")
        token = require_nonempty_str(to, "token", f"teams[{i}]")
        if team_id in seen_ids:
            raise err(422, "validation_failed", "duplicate team_id")
        if token in seen_tokens:
            raise err(422, "validation_failed", "duplicate token")
        seen_ids.add(team_id)
        seen_tokens.add(token)
        norm_teams.append({"team_id": team_id, "token": token})

    for tok, name in [(feed_token, "feed_token"), (scanner_token, "scanner_token"), (ops_token, "ops_token")]:
        if tok in seen_tokens:
            raise err(422, "validation_failed", f"duplicate token: {name}")
        seen_tokens.add(tok)
    if len({feed_token, scanner_token, ops_token}) != 3:
        raise err(422, "validation_failed", "feed/scanner/ops tokens must be distinct")

    team_ids = {t["team_id"] for t in norm_teams}
    seen_dep_ids: set[str] = set()
    norm_deps = []
    for i, d in enumerate(deployments):
        dobj = ensure_obj(d, f"deployments[{i}]")
        reject_unknown_keys(dobj, {"deployment_id", "team_id", "criticality", "windows"}, f"deployments[{i}]")
        dep_id = validate_id(require_nonempty_str(dobj, "deployment_id", f"deployments[{i}]"), "deployment_id")
        team_id = validate_id(require_nonempty_str(dobj, "team_id", f"deployments[{i}]"), "team_id")
        if dep_id in seen_dep_ids:
            raise err(422, "validation_failed", "duplicate deployment_id")
        seen_dep_ids.add(dep_id)
        if team_id not in team_ids:
            raise err(422, "validation_failed", "deployment.team_id must reference listed team")
        criticality = dobj.get("criticality")
        if not is_int(criticality) or criticality < 1 or criticality > 5:
            raise err(422, "validation_failed", "criticality must be integer 1-5")
        windows = dobj.get("windows")
        if not isinstance(windows, list) or len(windows) == 0:
            raise err(422, "validation_failed", "windows must be non-empty list")
        seen_w: set[int] = set()
        norm_w: list[int] = []
        for w in windows:
            if not is_int(w) or w < 0 or w > 6:
                raise err(422, "validation_failed", "windows entries must be integers 0-6")
            if w in seen_w:
                raise err(422, "validation_failed", "windows must be distinct")
            seen_w.add(w)
            norm_w.append(w)
        norm_deps.append({
            "deployment_id": dep_id,
            "team_id": team_id,
            "criticality": criticality,
            "windows": norm_w,
            "packages": [],
            "last_scan_day": None,
        })
    return {
        "teams": norm_teams,
        "deployments": norm_deps,
        "feed_token": feed_token,
        "scanner_token": scanner_token,
        "ops_token": ops_token,
    }


def build_reset_state(body: dict[str, Any]) -> dict[str, Any]:
    st = empty_state()
    st["feed_token"] = body["feed_token"]
    st["scanner_token"] = body["scanner_token"]
    st["ops_token"] = body["ops_token"]
    for t in body["teams"]:
        st["teams"][t["team_id"]] = {"team_id": t["team_id"], "token": t["token"]}
    for d in body["deployments"]:
        st["deployments"][d["deployment_id"]] = copy.deepcopy(d)
    tokens_ever = [body["feed_token"], body["scanner_token"], body["ops_token"]]
    tokens_ever += [t["token"] for t in body["teams"]]
    st["tokens_ever"] = sorted(set(tokens_ever))
    st["token_index"] = compute_token_index(st)
    return st


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}

@app.post("/_test/reset")
async def reset(request: Request) -> Response:
    raw = await request.body()
    body = parse_json_body(raw)
    norm = validate_reset_body(body)
    new_state = build_reset_state(norm)
    store.replace_state(new_state)
    return Response(status_code=204)


def _upgrade_v1_to_v2(doc: dict[str, Any]) -> dict[str, Any]:
    # Stage-1 export: every package is plain. Quarter continues from where export left it.
    st = copy.deepcopy(doc)
    st.setdefault("version", 2)
    st["version"] = 2
    st.setdefault("yanks", {})
    st.setdefault("freezes", [])
    st.setdefault("deployment_changes", {})
    # releases
    new_releases = {}
    for k, rel in st.get("releases", {}).items():
        rel = copy.deepcopy(rel)
        rel.setdefault("ecosystem", "plain")
        eco = rel.get("ecosystem", "plain")
        pkg = rel["package"]
        ver = rel["version"]
        nk = f"{eco}\x00{pkg}\x00{ver}"
        new_releases[nk] = rel
    st["releases"] = new_releases
    # advisories
    for aid, adv in st.get("advisories", {}).items():
        adv.setdefault("ecosystem", "plain")
    # deployments packages
    for did, dep in st.get("deployments", {}).items():
        pkgs = []
        for p in dep.get("packages", []):
            p = copy.deepcopy(p)
            p.setdefault("ecosystem", "plain")
            pkgs.append(p)
        pkgs.sort(key=lambda x: (x.get("ecosystem","plain"), x["package"]))
        dep["packages"] = pkgs
        dep.setdefault("baseline_criticality", dep.get("criticality"))
        dep.setdefault("baseline_windows", list(dep.get("windows", [])))
    # exposures
    for eid, exp in st.get("exposures", {}).items():
        exp.setdefault("ecosystem", "plain")
    # plans upgrades
    for day, plan in st.get("plans", {}).items():
        ups = []
        for u in plan.get("upgrades", []):
            u = copy.deepcopy(u)
            u.setdefault("ecosystem", "plain")
            ups.append(u)
        plan["upgrades"] = ups
    # normalize idempotency responses? they contain bodies we returned before; keep as-is.
    return st


def _validate_import_document(body: Any) -> dict[str, Any]:
    obj = ensure_obj(body)
    # accept stage-1 and stage-2 docs
    allowed = {
        "version", "highest_day", "teams", "deployments", "feed_token", "scanner_token", "ops_token",
        "tokens_ever", "idempotency", "releases", "advisories", "scans", "plans", "exposures",
        "deployment_changes", "yanks", "freezes",
    }
    reject_unknown_keys(obj, allowed)
    ver = obj.get("version")
    if ver == 1:
        obj = _upgrade_v1_to_v2(obj)
    elif ver == 2:
        obj = copy.deepcopy(obj)
    else:
        raise err(422, "validation_failed", "unsupported document version")
    obj.setdefault("deployment_changes", {})
    obj.setdefault("yanks", {})
    obj.setdefault("freezes", [])
    obj.setdefault("scans", {})
    if not is_int(obj.get("highest_day")) or obj["highest_day"] < 0:
        raise err(422, "validation_failed", "invalid highest_day")
    for k in ["teams", "deployments", "releases", "advisories", "scans", "plans", "exposures", "idempotency", "deployment_changes", "yanks"]:
        if not isinstance(obj.get(k), dict):
            raise err(422, "validation_failed", f"{k} must be object")
    if not isinstance(obj.get("freezes"), list):
        raise err(422, "validation_failed", "freezes must be list")
    if not isinstance(obj.get("tokens_ever"), list) or not all(isinstance(x, str) and x for x in obj["tokens_ever"]):
        raise err(422, "validation_failed", "tokens_ever invalid")
    for k in ["feed_token", "scanner_token", "ops_token"]:
        if not isinstance(obj.get(k), str) or not obj.get(k):
            raise err(422, "validation_failed", f"{k} invalid")
    # teams
    for tid, t in obj["teams"].items():
        if not isinstance(t, dict):
            raise err(422, "validation_failed", "invalid team record")
        reject_unknown_keys(t, {"team_id", "token"})
        if t.get("team_id") != tid or not isinstance(t.get("token"), str) or not t["token"]:
            raise err(422, "validation_failed", "invalid team record")
        validate_id(tid, "team_id")
    team_ids = set(obj["teams"].keys())
    # deployments
    for did, d in obj["deployments"].items():
        if not isinstance(d, dict):
            raise err(422, "validation_failed", "invalid deployment record")
        reject_unknown_keys(d, {"deployment_id", "team_id", "criticality", "windows", "packages", "last_scan_day", "baseline_criticality", "baseline_windows"})
        if d.get("deployment_id") != did:
            raise err(422, "validation_failed", "invalid deployment record")
        validate_id(did, "deployment_id")
        if d.get("team_id") not in team_ids:
            raise err(422, "validation_failed", "invalid deployment team_id")
        if not is_int(d.get("criticality")) or d["criticality"] < 1 or d["criticality"] > 5:
            raise err(422, "validation_failed", "invalid deployment criticality")
        wins = d.get("windows")
        if not isinstance(wins, list) or len(wins) == 0 or len(set(wins)) != len(wins):
            raise err(422, "validation_failed", "invalid deployment windows")
        for w in wins:
            if not is_int(w) or w < 0 or w > 6:
                raise err(422, "validation_failed", "invalid deployment windows")
        if not isinstance(d.get("packages"), list):
            raise err(422, "validation_failed", "invalid deployment packages")
        norm_pkgs = []
        seen_pkgs = set()
        for p in d["packages"]:
            if not isinstance(p, dict):
                raise err(422, "validation_failed", "invalid deployment package")
            reject_unknown_keys(p, {"ecosystem", "package", "version"})
            eco = normalize_ecosystem(p, "ecosystem") if "ecosystem" in p else "plain"
            name = validate_name(p.get("package"), "package")
            ver = version_str(p.get("version"), eco, "version")
            k = (eco, name)
            if k in seen_pkgs:
                raise err(422, "validation_failed", "duplicate package")
            seen_pkgs.add(k)
            norm_pkgs.append({"ecosystem": eco, "package": name, "version": ver})
        norm_pkgs.sort(key=lambda x: (x["ecosystem"], x["package"]))
        d["packages"] = norm_pkgs
        lsd = d.get("last_scan_day")
        if lsd is not None and (not is_int(lsd) or lsd < 0):
            raise err(422, "validation_failed", "invalid last_scan_day")
        d.setdefault("baseline_criticality", d["criticality"])
        d.setdefault("baseline_windows", list(d["windows"]))
    # tokens
    seen = set()
    for tok in [obj["feed_token"], obj["scanner_token"], obj["ops_token"]]:
        if tok in seen:
            raise err(422, "validation_failed", "duplicate tokens")
        seen.add(tok)
    for t in obj["teams"].values():
        tok = t["token"]
        if tok in seen:
            raise err(422, "validation_failed", "duplicate tokens")
        seen.add(tok)
    ever = set(obj["tokens_ever"])
    if not seen.issubset(ever):
        raise err(422, "validation_failed", "tokens_ever missing active token")
    # idempotency
    for caller_id, bucket in obj["idempotency"].items():
        if not isinstance(caller_id, str) or not isinstance(bucket, dict):
            raise err(422, "validation_failed", "invalid idempotency")
        for k, rec in bucket.items():
            if not isinstance(rec, dict):
                raise err(422, "validation_failed", "invalid idempotency record")
            for rk in ["key", "path", "body_hash", "status", "response"]:
                if rk not in rec:
                    raise err(422, "validation_failed", "invalid idempotency record")
            if rec["key"] != k or not isinstance(rec["path"], str) or not isinstance(rec["body_hash"], str):
                raise err(422, "validation_failed", "invalid idempotency record")
            if not is_int(rec["status"]):
                raise err(422, "validation_failed", "invalid idempotency record")
    # releases normalize
    new_releases = {}
    for k, rel in obj.get("releases", {}).items():
        if not isinstance(rel, dict):
            raise err(422, "validation_failed", "invalid release")
        eco = normalize_ecosystem(rel, "ecosystem") if "ecosystem" in rel else "plain"
        pkg = validate_name(rel.get("package"), "package")
        ver = version_str(rel.get("version"), eco, "version")
        day = rel.get("day")
        if not is_int(day) or day < 0:
            raise err(422, "validation_failed", "invalid release day")
        nr = {"ecosystem": eco, "package": pkg, "version": ver, "day": day}
        new_releases[f"{eco}\x00{pkg}\x00{ver}"] = nr
    obj["releases"] = new_releases
    # advisories normalize
    for aid, adv in obj.get("advisories", {}).items():
        if not isinstance(adv, dict):
            raise err(422, "validation_failed", "invalid advisory")
        eco = normalize_ecosystem(adv, "ecosystem") if "ecosystem" in adv else "plain"
        adv["ecosystem"] = eco
        adv["package"] = validate_name(adv.get("package"), "package")
        # ranges validation
        ranges = adv.get("ranges")
        if not isinstance(ranges, list):
            raise err(422, "validation_failed", "invalid advisory ranges")
        nr = []
        for i,r in enumerate(ranges):
            nr.append(parse_range(r, eco, f"ranges[{i}]"))
        adv["ranges"] = nr
        if not is_int(adv.get("severity")) or not is_int(adv.get("likelihood")):
            raise err(422, "validation_failed", "invalid advisory")
        if not is_int(adv.get("published_day")):
            raise err(422, "validation_failed", "invalid advisory")
        ed = adv.get("exploited_day")
        if ed is not None and (not is_int(ed) or ed < 0):
            raise err(422, "validation_failed", "invalid advisory")
    # yanks
    new_yanks = {}
    for k, y in obj.get("yanks", {}).items():
        if not isinstance(y, dict):
            raise err(422, "validation_failed", "invalid yank")
        eco = normalize_ecosystem(y, "ecosystem") if "ecosystem" in y else "plain"
        pkg = validate_name(y.get("package"), "package")
        ver = version_str(y.get("version"), eco, "version")
        day = y.get("day")
        if not is_int(day) or day < 0:
            raise err(422, "validation_failed", "invalid yank day")
        ny = {"ecosystem": eco, "package": pkg, "version": ver, "day": day}
        new_yanks[f"{eco}\x00{pkg}\x00{ver}"] = ny
    obj["yanks"] = new_yanks
    # freezes
    norm_freezes = []
    for fr in obj.get("freezes", []):
        if not isinstance(fr, dict):
            raise err(422, "validation_failed", "invalid freeze")
        dep_id = validate_id(fr.get("deployment_id"), "deployment_id")
        if dep_id not in obj["deployments"]:
            raise err(422, "validation_failed", "freeze references unknown deployment")
        if not is_int(fr.get("from")) or not is_int(fr.get("until")) or not is_int(fr.get("day")):
            raise err(422, "validation_failed", "invalid freeze")
        if fr["day"] < 0 or fr["from"] < fr["day"] or fr["until"] < fr["from"]:
            raise err(422, "validation_failed", "invalid freeze")
        norm_freezes.append({"deployment_id": dep_id, "from": fr["from"], "until": fr["until"], "day": fr["day"]})
    obj["freezes"] = norm_freezes
    # exposures/plans light normalization
    for eid, exp in obj.get("exposures", {}).items():
        if isinstance(exp, dict):
            exp.setdefault("ecosystem", "plain")
    for day, plan in obj.get("plans", {}).items():
        if isinstance(plan, dict):
            for u in plan.get("upgrades", []):
                if isinstance(u, dict):
                    u.setdefault("ecosystem", "plain")
    return obj


@app.get("/_test/export")
async def export_state() -> JSONResponse:
    snap = store.snapshot()
    snap.pop("token_index", None)
    return JSONResponse(status_code=200, content=snap)


@app.post("/_test/import")
async def import_state(request: Request) -> Response:
    raw = await request.body()
    body = parse_json_body(raw)
    new_state = _validate_import_document(body)
    store.replace_state(new_state)
    return Response(status_code=204)


@app.post("/tokens")
async def post_tokens(request: Request, authorization: str | None = Header(default=None), idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> JSONResponse:
    raw = await request.body()

    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"ops"})
        body = parse_json_body(raw)
        obj = ensure_obj(body)
        allowed = {"role", "feed", "scanner", "team_id", "token", "day"}
        reject_unknown_keys(obj, allowed)
        day = require_day(obj)
        token_value = require_nonempty_str(obj, "token")
        selectors = [k for k in ["role", "feed", "scanner", "team_id"] if k in obj]
        if len(selectors) != 1:
            raise err(422, "validation_failed", "body must name exactly one of role, feed, scanner, team_id")
        sel = selectors[0]
        target_kind = None
        target_team = None
        if sel == "role":
            rv = obj["role"]
            if not isinstance(rv, str) or rv not in ("feed", "scanner", "team"):
                raise err(422, "validation_failed", "role must be feed, scanner, or team")
            if rv == "team":
                raise err(422, "validation_failed", "team token requires team_id")
            target_kind = rv
        elif sel == "feed":
            if obj["feed"] is not True:
                raise err(422, "validation_failed", "feed selector must be true")
            target_kind = "feed"
        elif sel == "scanner":
            if obj["scanner"] is not True:
                raise err(422, "validation_failed", "scanner selector must be true")
            target_kind = "scanner"
        elif sel == "team_id":
            target_team = validate_id(require_nonempty_str(obj, "team_id"), "team_id")
            target_kind = "team"

        key = require_idempotency_key(idempotency_key)
        is_replay, rec = check_idempotency(st, caller, key, "/tokens", obj, True, day)
        if is_replay:
            return JSONResponse(status_code=rec["status"], content=rec["response"])

        if target_kind == "team":
            if target_team not in st["teams"]:
                status = 404
                resp = {"error": {"code": "not_found", "message": "unknown team"}}
                store_idempotency(st, caller, key, "/tokens", obj, status, resp)
                return JSONResponse(status_code=status, content=resp)
        ever = set(st.get("tokens_ever", []))
        idx = st.get("token_index") or compute_token_index(st)
        if token_value in ever or token_value in idx:
            status = 409
            resp = {"error": {"code": "token_taken", "message": "token already held or previously held"}}
            store_idempotency(st, caller, key, "/tokens", obj, status, resp)
            return JSONResponse(status_code=status, content=resp)

        if target_kind == "feed":
            st["feed_token"] = token_value
            resp = {"token": {"role": "feed", "day": day}}
        elif target_kind == "scanner":
            st["scanner_token"] = token_value
            resp = {"token": {"role": "scanner", "day": day}}
        else:
            st["teams"][target_team]["token"] = token_value
            resp = {"token": {"team_id": target_team, "day": day}}

        ever.add(token_value)
        st["tokens_ever"] = sorted(ever)
        st["token_index"] = compute_token_index(st)

        status = 200
        store_idempotency(st, caller, key, "/tokens", obj, status, resp)
        advance_highest_day(st, day, status)
        return JSONResponse(status_code=status, content=resp)

    return store.mutate(op)


def parse_release_body(obj: Any) -> dict[str, Any]:
    o = ensure_obj(obj)
    reject_unknown_keys(o, {"ecosystem", "package", "version", "day"})
    ecosystem = normalize_ecosystem(o, "ecosystem") if "ecosystem" in o else "plain"
    if "package" not in o:
        raise err(422, "validation_failed", "package is required")
    package = validate_name(o["package"], "package")
    if "version" not in o:
        raise err(422, "validation_failed", "version is required")
    version = version_str(o["version"], ecosystem, "version")
    day = require_day(o)
    return {"ecosystem": ecosystem, "package": package, "version": version, "day": day}


@app.post("/releases")
async def post_releases(request: Request, authorization: str | None = Header(default=None), idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> JSONResponse:
    raw = await request.body()
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"feed"})
        body = parse_json_body(raw)
        rel = parse_release_body(body)
        key = require_idempotency_key(idempotency_key)
        is_replay, rec = check_idempotency(st, caller, key, "/releases", body, True, rel["day"])
        if is_replay:
            return JSONResponse(status_code=rec["status"], content=rec["response"])
        existing_same = find_release(st, rel["ecosystem"], rel["package"], rel["version"])
        if existing_same is not None:
            status = 409
            resp = {"error": {"code": "already_released", "message": "release already exists"}}
            store_idempotency(st, caller, key, "/releases", body, status, resp)
            return JSONResponse(status_code=status, content=resp)
        for ex in st.setdefault("releases", {}).values():
            if ex.get("ecosystem", "plain") == rel["ecosystem"] and ex["package"] == rel["package"] and version_key(ex["version"], rel["ecosystem"]) > version_key(rel["version"], rel["ecosystem"]):
                status = 409
                resp = {"error": {"code": "newer_version_exists", "message": "newer version already released for package"}}
                store_idempotency(st, caller, key, "/releases", body, status, resp)
                return JSONResponse(status_code=status, content=resp)
        rk = f"{rel['ecosystem']}\x00{rel['package']}\x00{rel['version']}"
        st["releases"][rk] = {"ecosystem": rel["ecosystem"], "package": rel["package"], "version": rel["version"], "day": rel["day"]}
        status = 201
        resp = {"release": {"ecosystem": rel["ecosystem"], "package": rel["package"], "version": rel["version"], "day": rel["day"]}}
        store_idempotency(st, caller, key, "/releases", body, status, resp)
        advance_highest_day(st, rel["day"], status)
        return JSONResponse(status_code=status, content=resp)
    return store.mutate(op)


def parse_advisory_body(obj: Any) -> dict[str, Any]:
    o = ensure_obj(obj)
    reject_unknown_keys(o, {"ecosystem", "advisory_id", "package", "ranges", "severity", "likelihood", "day"})
    ecosystem = normalize_ecosystem(o, "ecosystem") if "ecosystem" in o else "plain"
    advisory_id = validate_id(require_nonempty_str(o, "advisory_id"), "advisory_id")
    package = validate_name(require_nonempty_str(o, "package"), "package")
    if "ranges" not in o or not isinstance(o["ranges"], list):
        raise err(422, "validation_failed", "ranges must be a list")
    if len(o["ranges"]) < 1 or len(o["ranges"]) > 10:
        raise err(422, "validation_failed", "ranges must have 1-10 items")
    ranges = [parse_range(r, ecosystem, f"ranges[{i}]") for i, r in enumerate(o["ranges"])]
    if "severity" not in o or not is_int(o["severity"]) or o["severity"] < 0 or o["severity"] > 100:
        raise err(422, "validation_failed", "severity must be integer 0-100")
    if "likelihood" not in o or not is_int(o["likelihood"]) or o["likelihood"] < 0 or o["likelihood"] > 1000:
        raise err(422, "validation_failed", "likelihood must be integer 0-1000")
    day = require_day(o)
    return {"ecosystem": ecosystem, "advisory_id": advisory_id, "package": package, "ranges": ranges, "severity": o["severity"], "likelihood": o["likelihood"], "day": day}


@app.post("/advisories")
async def post_advisories(request: Request, authorization: str | None = Header(default=None), idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> JSONResponse:
    raw = await request.body()
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"feed"})
        body = parse_json_body(raw)
        adv = parse_advisory_body(body)
        key = require_idempotency_key(idempotency_key)
        is_replay, rec = check_idempotency(st, caller, key, "/advisories", body, True, adv["day"])
        if is_replay:
            return JSONResponse(status_code=rec["status"], content=rec["response"])
        if adv["advisory_id"] in st.setdefault("advisories", {}):
            status = 409
            resp = {"error": {"code": "already_exists", "message": "advisory already exists"}}
            store_idempotency(st, caller, key, "/advisories", body, status, resp)
            return JSONResponse(status_code=status, content=resp)
        record = {
            "ecosystem": adv["ecosystem"],
            "advisory_id": adv["advisory_id"],
            "package": adv["package"],
            "ranges": adv["ranges"],
            "severity": adv["severity"],
            "likelihood": adv["likelihood"],
            "published_day": adv["day"],
            "exploited_day": None,
        }
        st["advisories"][adv["advisory_id"]] = record
        recompute_exposures_for_advisory(st, record, adv["day"])
        status = 201
        resp = {"advisory": advisory_view(record)}
        store_idempotency(st, caller, key, "/advisories", body, status, resp)
        advance_highest_day(st, adv["day"], status)
        return JSONResponse(status_code=status, content=resp)
    return store.mutate(op)


@app.post("/advisories/{advisory_id}/exploited")
async def post_advisory_exploited(advisory_id: str, request: Request, authorization: str | None = Header(default=None), idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> JSONResponse:
    raw = await request.body()
    path = f"/advisories/{advisory_id}/exploited"
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"feed"})
        aid = validate_id(advisory_id, "advisory_id")
        adv_exists = st.setdefault("advisories", {}).get(aid)
        if adv_exists is None:
            raise err(404, "not_found", "unknown advisory")
        body = parse_json_body(raw)
        o = ensure_obj(body)
        reject_unknown_keys(o, {"day"})
        day = require_day(o)
        key = require_idempotency_key(idempotency_key)
        is_replay, rec = check_idempotency(st, caller, key, path, body, True, day)
        if is_replay:
            return JSONResponse(status_code=rec["status"], content=rec["response"])
        adv = st.setdefault("advisories", {}).get(aid)
        if adv is None:
            status = 404
            resp = {"error": {"code": "not_found", "message": "unknown advisory"}}
            store_idempotency(st, caller, key, path, body, status, resp)
            return JSONResponse(status_code=status, content=resp)
        if adv.get("exploited_day") is not None:
            status = 409
            resp = {"error": {"code": "already_exploited", "message": "advisory already exploited"}}
            store_idempotency(st, caller, key, path, body, status, resp)
            return JSONResponse(status_code=status, content=resp)
        adv["exploited_day"] = day
        mark_advisory_exploited_on_exposures(st, aid)
        status = 200
        resp = {"advisory": advisory_view(adv)}
        store_idempotency(st, caller, key, path, body, status, resp)
        advance_highest_day(st, day, status)
        return JSONResponse(status_code=status, content=resp)
    return store.mutate(op)


@app.get("/advisories/{advisory_id}")
async def get_advisory(advisory_id: str, authorization: str | None = Header(default=None)) -> JSONResponse:
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"ops"})
        aid = validate_id(advisory_id, "advisory_id")
        adv = st.setdefault("advisories", {}).get(aid)
        if adv is None:
            raise err(404, "not_found", "unknown advisory")
        return JSONResponse(status_code=200, content={"advisory": advisory_view(adv)})
    return store.read(op)


@app.post("/yanks")
async def post_yanks(request: Request, authorization: str | None = Header(default=None), idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> JSONResponse:
    raw = await request.body()
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"feed"})
        body = parse_json_body(raw)
        o = ensure_obj(body)
        reject_unknown_keys(o, {"ecosystem", "package", "version", "day"})
        ecosystem = normalize_ecosystem(o, "ecosystem") if "ecosystem" in o else "plain"
        package = validate_name(require_nonempty_str(o, "package"), "package")
        version = version_str(o.get("version"), ecosystem, "version")
        day = require_day(o)
        key = require_idempotency_key(idempotency_key)
        is_replay, rec = check_idempotency(st, caller, key, "/yanks", body, True, day)
        if is_replay:
            return JSONResponse(status_code=rec["status"], content=rec["response"])
        rel = find_release(st, ecosystem, package, version)
        if rel is None:
            status = 409
            resp = {"error": {"code": "unknown_release", "message": "release not found"}}
            store_idempotency(st, caller, key, "/yanks", body, status, resp)
            return JSONResponse(status_code=status, content=resp)
        if is_yanked(st, ecosystem, package, rel["version"]):
            status = 409
            resp = {"error": {"code": "already_yanked", "message": "release already yanked"}}
            store_idempotency(st, caller, key, "/yanks", body, status, resp)
            return JSONResponse(status_code=status, content=resp)
        yk = f"{ecosystem}\x00{package}\x00{rel['version']}"
        st.setdefault("yanks", {})[yk] = {"ecosystem": ecosystem, "package": package, "version": rel["version"], "day": day}
        status = 200
        resp = {"yank": {"ecosystem": ecosystem, "package": package, "version": rel["version"], "day": day}}
        store_idempotency(st, caller, key, "/yanks", body, status, resp)
        advance_highest_day(st, day, status)
        return JSONResponse(status_code=status, content=resp)
    return store.mutate(op)


@app.post("/freezes")
async def post_freezes(request: Request, authorization: str | None = Header(default=None), idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> JSONResponse:
    raw = await request.body()
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"team", "ops"})
        body = parse_json_body(raw)
        o = ensure_obj(body)
        reject_unknown_keys(o, {"deployment_id", "from", "until", "day"})
        dep_id = validate_id(require_nonempty_str(o, "deployment_id"), "deployment_id")
        day = require_day(o)
        if "from" not in o or not is_int(o["from"]):
            raise err(422, "validation_failed", "from must be integer")
        if "until" not in o or not is_int(o["until"]):
            raise err(422, "validation_failed", "until must be integer")
        from_day = o["from"]
        until_day = o["until"]
        if from_day < day:
            raise err(422, "validation_failed", "from must be >= day")
        if until_day < from_day:
            raise err(422, "validation_failed", "until must be >= from")
        key = require_idempotency_key(idempotency_key)
        is_replay, rec = check_idempotency(st, caller, key, "/freezes", body, True, day)
        if is_replay:
            return JSONResponse(status_code=rec["status"], content=rec["response"])
        dep = st.setdefault("deployments", {}).get(dep_id)
        if dep is None:
            status = 404
            resp = {"error": {"code": "not_found", "message": "unknown deployment"}}
            store_idempotency(st, caller, key, "/freezes", body, status, resp)
            return JSONResponse(status_code=status, content=resp)
        if caller.get("kind") == "team" and caller.get("team_id") != dep.get("team_id"):
            status = 404
            resp = {"error": {"code": "not_found", "message": "unknown deployment"}}
            store_idempotency(st, caller, key, "/freezes", body, status, resp)
            return JSONResponse(status_code=status, content=resp)
        freeze = {"deployment_id": dep_id, "from": from_day, "until": until_day, "day": day}
        st.setdefault("freezes", []).append(freeze)
        status = 201
        resp = {"freeze": copy.deepcopy(freeze)}
        store_idempotency(st, caller, key, "/freezes", body, status, resp)
        advance_highest_day(st, day, status)
        return JSONResponse(status_code=status, content=resp)
    return store.mutate(op)


@app.post("/deployments/{deployment_id}/scans")
async def post_scan(deployment_id: str, request: Request, authorization: str | None = Header(default=None), idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> JSONResponse:
    raw = await request.body()
    path = f"/deployments/{deployment_id}/scans"
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"scanner"})
        dep_id = validate_id(deployment_id, "deployment_id")
        dep = st.setdefault("deployments", {}).get(dep_id)
        if dep is None:
            raise err(404, "not_found", "unknown deployment")
        body = parse_json_body(raw)
        o = ensure_obj(body)
        reject_unknown_keys(o, {"day", "packages"})
        day = require_day(o)
        if "packages" not in o:
            raise err(422, "validation_failed", "packages is required")
        packages = validate_packages_list(o["packages"], "packages")
        key = require_idempotency_key(idempotency_key)
        is_replay, rec = check_idempotency(st, caller, key, path, body, True, day)
        if is_replay:
            return JSONResponse(status_code=rec["status"], content=rec["response"])
        for p in packages:
            rel = find_release(st, p["ecosystem"], p["package"], p["version"])
            if rel is None:
                status = 409
                resp = {"error": {"code": "unknown_release", "message": f"unknown release {p['ecosystem']} {p['package']}@{p['version']}"}}
                store_idempotency(st, caller, key, path, body, status, resp)
                return JSONResponse(status_code=status, content=resp)
        dep["packages"] = packages
        dep["last_scan_day"] = day
        recompute_exposures_for_deployment(st, dep, day)
        status = 200
        resp = {"deployment": deployment_view(dep)}
        store_idempotency(st, caller, key, path, body, status, resp)
        advance_highest_day(st, day, status)
        return JSONResponse(status_code=status, content=resp)
    return store.mutate(op)


@app.get("/deployments/{deployment_id}")
async def get_deployment(deployment_id: str, authorization: str | None = Header(default=None)) -> JSONResponse:
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"team", "ops"})
        dep_id = validate_id(deployment_id, "deployment_id")
        dep = st.setdefault("deployments", {}).get(dep_id)
        if dep is None:
            raise err(404, "not_found", "unknown deployment")
        if caller.get("kind") == "team" and caller.get("team_id") != dep.get("team_id"):
            raise err(404, "not_found", "unknown deployment")
        return JSONResponse(status_code=200, content={"deployment": deployment_view(dep)})
    return store.read(op)


@app.post("/deployments/{deployment_id}/changes")
async def post_change(deployment_id: str, request: Request, authorization: str | None = Header(default=None), idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> JSONResponse:
    raw = await request.body()
    path = f"/deployments/{deployment_id}/changes"
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"ops"})
        dep_id = validate_id(deployment_id, "deployment_id")
        dep = st.setdefault("deployments", {}).get(dep_id)
        if dep is None:
            raise err(404, "not_found", "unknown deployment")
        body = parse_json_body(raw)
        o = ensure_obj(body)
        reject_unknown_keys(o, {"day", "criticality", "windows"})
        day = require_day(o)
        if "criticality" not in o and "windows" not in o:
            raise err(422, "validation_failed", "change must include criticality or windows")
        new_criticality = dep["criticality"]
        new_windows = dep["windows"]
        if "criticality" in o:
            c = o["criticality"]
            if not is_int(c) or c < 1 or c > 5:
                raise err(422, "validation_failed", "criticality must be integer 1-5")
            new_criticality = c
        if "windows" in o:
            windows = o["windows"]
            if not isinstance(windows, list) or len(windows) == 0:
                raise err(422, "validation_failed", "windows must be non-empty list")
            seen_w: set[int] = set()
            norm_w: list[int] = []
            for w in windows:
                if not is_int(w) or w < 0 or w > 6:
                    raise err(422, "validation_failed", "windows entries must be integers 0-6")
                if w in seen_w:
                    raise err(422, "validation_failed", "windows must be distinct")
                seen_w.add(w)
                norm_w.append(w)
            new_windows = norm_w
        key = require_idempotency_key(idempotency_key)
        is_replay, rec = check_idempotency(st, caller, key, path, body, True, day)
        if is_replay:
            return JSONResponse(status_code=rec["status"], content=rec["response"])
        if "baseline_criticality" not in dep:
            dep["baseline_criticality"] = dep["criticality"]
            dep["baseline_windows"] = list(dep["windows"])
        st.setdefault("deployment_changes", {}).setdefault(dep_id, []).append({
            "day": day, "criticality": new_criticality, "windows": list(new_windows)
        })
        dep["criticality"] = new_criticality
        dep["windows"] = list(new_windows)
        status = 200
        resp = {"deployment": deployment_view(dep)}
        store_idempotency(st, caller, key, path, body, status, resp)
        advance_highest_day(st, day, status)
        return JSONResponse(status_code=status, content=resp)
    return store.mutate(op)


def get_criticality_for_day(st: dict[str, Any], dep: dict, day: int) -> int:
    changes = st.get("deployment_changes", {}).get(dep["deployment_id"], [])
    best = None
    for ch in changes:
        if ch["day"] <= day:
            if best is None or ch["day"] >= best["day"]:
                best = ch
    if best is not None:
        return best["criticality"]
    return dep.get("baseline_criticality", dep["criticality"])


def deployment_windows_for_day(st: dict[str, Any], dep: dict, day: int) -> list[int]:
    changes = st.get("deployment_changes", {}).get(dep["deployment_id"], [])
    best = None
    for ch in changes:
        if ch["day"] <= day:
            if best is None or ch["day"] >= best["day"]:
                best = ch
    if best is not None:
        return list(best["windows"])
    return list(dep.get("baseline_windows", dep.get("windows", [])))


def deployment_windows_include_for_day(st: dict[str, Any], dep: dict, day: int) -> bool:
    return (day % 7) in set(deployment_windows_for_day(st, dep, day))


def exposure_weight(st: dict[str, Any], dep: dict, adv: dict, exp: dict, day: int) -> int:
    criticality = get_criticality_for_day(st, dep, day)
    exploited_factor = 10 if (adv.get("exploited_day") is not None and adv.get("exploited_day") <= day) else 1
    overdue_factor = 5 if day > exp["fix_by"] else 1
    return criticality * adv["severity"] * exploited_factor * overdue_factor


@app.get("/exposures")
async def get_exposures(request: Request, authorization: str | None = Header(default=None), deployment_id: str | None = None, ecosystem: str | None = None, limit: int = 100, after: str | None = None) -> JSONResponse:
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"team", "ops"})
        if not is_int(limit) or limit < 1 or limit > 500:
            raise err(422, "validation_failed", "limit must be 1-500")
        after_dep = None
        after_adv = None
        if after is not None:
            if not isinstance(after, str) or "/" not in after:
                raise err(422, "validation_failed", "after must be <deployment_id>/<advisory_id>")
            parts = after.split("/", 1)
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise err(422, "validation_failed", "after must be <deployment_id>/<advisory_id>")
            after_dep, after_adv = parts[0], parts[1]
            validate_id(after_dep, "deployment_id")
            validate_id(after_adv, "advisory_id")
        if ecosystem is not None:
            validate_ecosystem(ecosystem, "ecosystem")
        if deployment_id is not None:
            dep_id = validate_id(deployment_id, "deployment_id")
            dep = st.setdefault("deployments", {}).get(dep_id)
            if dep is None:
                raise err(404, "not_found", "unknown deployment")
            if caller.get("kind") == "team" and caller.get("team_id") != dep.get("team_id"):
                raise err(404, "not_found", "unknown deployment")
        highest = st.get("highest_day", 0)
        rows = []
        for e in st.setdefault("exposures", {}).values():
            if e.get("closed_day") is not None:
                continue
            if ecosystem is not None and e.get("ecosystem", "plain") != ecosystem:
                continue
            if deployment_id is not None and e["deployment_id"] != deployment_id:
                continue
            if caller.get("kind") == "team":
                dep = st.get("deployments", {}).get(e["deployment_id"])
                if dep is None or dep.get("team_id") != caller.get("team_id"):
                    continue
            rows.append(exposure_view(e, highest))
        rows.sort(key=lambda x: (x["deployment_id"], x["advisory_id"]))
        if after is not None:
            rows = [r for r in rows if (r["deployment_id"], r["advisory_id"]) > (after_dep, after_adv)]
        has_more = len(rows) > limit
        return JSONResponse(status_code=200, content={"exposures": rows[:limit], "has_more": has_more})
    return store.read(op)


@app.post("/plans")
async def post_plans(request: Request, authorization: str | None = Header(default=None), idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> JSONResponse:
    raw = await request.body()
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"ops"})
        body = parse_json_body(raw)
        o = ensure_obj(body)
        reject_unknown_keys(o, {"day", "slots"})
        day = require_day(o)
        if "slots" not in o or not is_int(o["slots"]) or o["slots"] < 0 or o["slots"] > 1000:
            raise err(422, "validation_failed", "slots must be integer 0-1000")
        slots = o["slots"]
        key = require_idempotency_key(idempotency_key)
        is_replay, rec = check_idempotency(st, caller, key, "/plans", body, True, day)
        if is_replay:
            return JSONResponse(status_code=rec["status"], content=rec["response"])
        plan_key = str(day)
        if plan_key in st.setdefault("plans", {}):
            status = 409
            resp = {"error": {"code": "already_planned", "message": "plan already exists for day"}}
            store_idempotency(st, caller, key, "/plans", body, status, resp)
            return JSONResponse(status_code=status, content=resp)

        candidates = []
        for e in st.setdefault("exposures", {}).values():
            if e.get("closed_day") is not None:
                continue
            dep = st.get("deployments", {}).get(e["deployment_id"])
            adv = st.get("advisories", {}).get(e["advisory_id"])
            if dep is None or adv is None:
                continue
            if deployment_is_frozen(st, dep["deployment_id"], day):
                continue
            if not deployment_windows_include_for_day(st, dep, day):
                continue
            pkg_map = {(p.get("ecosystem","plain"), p["package"]): p["version"] for p in dep.get("packages", [])}
            eco = adv.get("ecosystem", "plain")
            cur_ver = pkg_map.get((eco, adv["package"]))
            if cur_ver is None:
                continue
            if not advisory_affects(adv, eco, adv["package"], cur_ver):
                continue
            closing_versions = []
            for rel in st.setdefault("releases", {}).values():
                if rel.get("ecosystem", "plain") != eco or rel["package"] != adv["package"]:
                    continue
                rv = rel["version"]
                if version_key(rv, eco) <= version_key(cur_ver, eco):
                    continue
                if is_yanked(st, eco, adv["package"], rv):
                    continue
                if not advisory_affects(adv, eco, adv["package"], rv):
                    closing_versions.append(rv)
            if not closing_versions:
                continue
            closing_versions.sort(key=lambda v: version_key(v, eco))
            target = closing_versions[0]
            w = exposure_weight(st, dep, adv, e, day)
            candidates.append({
                "weight": w,
                "deployment_id": dep["deployment_id"],
                "advisory_id": adv["advisory_id"],
                "ecosystem": eco,
                "package": adv["package"],
                "target_version": target,
            })
        candidates.sort(key=lambda x: (-x["weight"], x["deployment_id"], x["advisory_id"]))

        upgrades = []
        used_slots = set()  # slot keys
        upgraded_pairs = set() # (deployment_id, ecosystem, package)
        for c in candidates:
            pair = (c["deployment_id"], c["ecosystem"], c["package"])
            if pair in upgraded_pairs:
                continue
            slot_key = (c["ecosystem"], c["package"], c["target_version"]) if c["ecosystem"] != "plain" else ("plain", c["deployment_id"], c["package"], c["target_version"])
            # but wait: "each plain upgrade takes its own slot"; also max one upgrade per deployment and package overall.
            # slot accounting is by slots consumed, not by (dep,package) uniqueness except rule 3 says "at most one upgrade per deployment and package".
            # For non-plain, same (ecosystem,package,version) across deployments shares one slot.
            if slot_key in used_slots:
                # slot already paid for; still counts as upgrade but not extra slot
                upgrades.append({"deployment_id": c["deployment_id"], "ecosystem": c["ecosystem"], "package": c["package"], "version": c["target_version"]})
                upgraded_pairs.add(pair)
                continue
            if len(used_slots) >= slots:
                break
            used_slots.add(slot_key)
            upgrades.append({"deployment_id": c["deployment_id"], "ecosystem": c["ecosystem"], "package": c["package"], "version": c["target_version"]})
            upgraded_pairs.add(pair)

        plan = {"day": day, "slots": slots, "upgrades": upgrades}
        st["plans"][plan_key] = plan
        status = 201
        resp = {"plan": plan}
        store_idempotency(st, caller, key, "/plans", body, status, resp)
        advance_highest_day(st, day, status)
        return JSONResponse(status_code=status, content=resp)
    return store.mutate(op)


@app.get("/summary")
async def get_summary(authorization: str | None = Header(default=None)) -> JSONResponse:
    def op(st: dict[str, Any]) -> JSONResponse:
        caller = auth_caller(st, authorization)
        require_role(caller, {"ops"})
        highest = st.get("highest_day", 0)
        open_exposures = 0
        overdue = 0
        exploited_open = 0
        risk = 0
        for e in st.setdefault("exposures", {}).values():
            if e.get("closed_day") is not None:
                continue
            dep = st.get("deployments", {}).get(e["deployment_id"])
            adv = st.get("advisories", {}).get(e["advisory_id"])
            if dep is None or adv is None:
                continue
            open_exposures += 1
            is_overdue = highest > e["fix_by"]
            if is_overdue:
                overdue += 1
            is_exploited = bool(e.get("exploited", False))
            if is_exploited:
                exploited_open += 1
            risk += exposure_weight(st, dep, adv, e, highest)
        return JSONResponse(status_code=200, content={
            "day": highest,
            "open_exposures": open_exposures,
            "overdue": overdue,
            "exploited_open": exploited_open,
            "risk": risk,
        })
    return store.read(op)


DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Exposure Dashboard</title>
  <style>
    body { font-family: Arial, sans-serif; margin: 24px; color: #222; }
    .row { margin: 12px 0; }
    label { margin-right: 8px; }
    input, select, button { padding: 6px 8px; margin-right: 8px; }
    .summary span { display: inline-block; min-width: 40px; margin-right: 16px; font-weight: bold; }
    .error { color: #b00020; margin: 12px 0; }
    .hidden { display: none; }
    table { border-collapse: collapse; width: 100%; margin-top: 12px; }
    th, td { border: 1px solid #ddd; padding: 8px; text-align: left; }
    th { background: #f5f5f5; }
  </style>
</head>
<body>
  <h1>Exposure Dashboard</h1>
  <div class="row">
    <label for="dashboard-token">Ops token</label>
    <input id="dashboard-token" data-testid="dashboard-token" type="text" autocomplete="off">
    <button id="dashboard-open" data-testid="dashboard-open">Open</button>
    <button id="dashboard-refresh" data-testid="dashboard-refresh">Refresh</button>
  </div>
  <div id="dashboard-error" data-testid="dashboard-error" class="error hidden"></div>

  <div id="summary-block" class="hidden">
    <h2>Summary</h2>
    <div class="summary">
      Day: <span id="summary-day" data-testid="summary-day"></span>
      Open: <span id="summary-open-exposures" data-testid="summary-open-exposures"></span>
      Overdue: <span id="summary-overdue" data-testid="summary-overdue"></span>
      Exploited open: <span id="summary-exploited-open" data-testid="summary-exploited-open"></span>
      Risk: <span id="summary-risk" data-testid="summary-risk"></span>
    </div>
  </div>

  <div id="exposures-block" class="hidden">
    <h2>Exposures</h2>
    <div class="row">
      <label for="exposures-ecosystem">Ecosystem</label>
      <select id="exposures-ecosystem" data-testid="exposures-ecosystem">
        <option value="">All ecosystems</option>
        <option value="plain">plain</option>
        <option value="wren">wren</option>
        <option value="heron">heron</option>
        <option value="crane">crane</option>
      </select>
    </div>
    <table>
      <thead>
        <tr><th>Deployment</th><th>Advisory</th><th>Package</th><th>Version</th><th>Fix by</th><th>State</th></tr>
      </thead>
      <tbody id="exposures" data-testid="exposures"></tbody>
    </table>
  </div>

<script>
(function() {
  const tokenInput = document.getElementById('dashboard-token');
  const openBtn = document.getElementById('dashboard-open');
  const refreshBtn = document.getElementById('dashboard-refresh');
  const errorEl = document.getElementById('dashboard-error');
  const summaryBlock = document.getElementById('summary-block');
  const exposuresBlock = document.getElementById('exposures-block');
  const ecoSelect = document.getElementById('exposures-ecosystem');
  const exposuresBody = document.getElementById('exposures');
  let loaded = false;

  function showError(msg) {
    errorEl.textContent = msg;
    errorEl.classList.remove('hidden');
    summaryBlock.classList.add('hidden');
    exposuresBlock.classList.add('hidden');
    exposuresBody.innerHTML = '';
    // remove summary/exposure testid elements content? keep elements but hidden
    ['summary-day','summary-open-exposures','summary-overdue','summary-exploited-open','summary-risk'].forEach(id => {
      const el = document.getElementById(id); if (el) el.textContent = '';
    });
    loaded = false;
  }
  function clearError() {
    errorEl.textContent = '';
    errorEl.classList.add('hidden');
  }
  function esc(s) {
    return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
  }
  function stateOf(exp) {
    if (exp.exploited) return 'exploited';
    if (exp.overdue) return 'overdue';
    return 'open';
  }
  async function loadFleet() {
    const token = tokenInput.value;
    clearError();
    const headers = { 'Authorization': 'Bearer ' + token };
    let summaryRes;
    try {
      summaryRes = await fetch('/summary', { headers });
    } catch (e) {
      showError('Network error');
      return;
    }
    if (summaryRes.status !== 200) {
      let msg = 'Request failed';
      try { const j = await summaryRes.json(); if (j && j.error && j.error.message) msg = j.error.message; else if (j && j.error && j.error.code) msg = j.error.code; } catch(_) {}
      if (summaryRes.status === 401 || summaryRes.status === 403) {
        msg = (msg && msg !== 'Request failed') ? msg : 'Invalid token';
      }
      showError(msg);
      return;
    }
    const summary = await summaryRes.json();
    const eco = ecoSelect.value;
    let url = '/exposures?limit=50';
    if (eco) url += '&ecosystem=' + encodeURIComponent(eco);
    let expRes;
    try {
      expRes = await fetch(url, { headers });
    } catch (e) {
      showError('Network error');
      return;
    }
    if (expRes.status !== 200) {
      let msg = 'Request failed';
      try { const j = await expRes.json(); if (j && j.error && j.error.message) msg = j.error.message; } catch(_) {}
      showError(msg);
      return;
    }
    const exposures = await expRes.json();
    document.getElementById('summary-day').textContent = String(summary.day);
    document.getElementById('summary-open-exposures').textContent = String(summary.open_exposures);
    document.getElementById('summary-overdue').textContent = String(summary.overdue);
    document.getElementById('summary-exploited-open').textContent = String(summary.exploited_open);
    document.getElementById('summary-risk').textContent = String(summary.risk);
    exposuresBody.innerHTML = '';
    (exposures.exposures || []).forEach(exp => {
      const id = String(exp.deployment_id) + '/' + String(exp.advisory_id);
      const tr = document.createElement('tr');
      tr.setAttribute('data-testid', 'exposure-' + id);
      tr.innerHTML =
        '<td>' + esc(exp.deployment_id) + '</td>' +
        '<td>' + esc(exp.advisory_id) + '</td>' +
        '<td data-testid="exposure-' + esc(id) + '-package">' + esc(exp.ecosystem + ' ' + exp.package) + '</td>' +
        '<td data-testid="exposure-' + esc(id) + '-version">' + esc(exp.version) + '</td>' +
        '<td data-testid="exposure-' + esc(id) + '-due">' + esc(exp.fix_by) + '</td>' +
        '<td data-testid="exposure-' + esc(id) + '-state">' + esc(stateOf(exp)) + '</td>';
      exposuresBody.appendChild(tr);
    });
    summaryBlock.classList.remove('hidden');
    exposuresBlock.classList.remove('hidden');
    loaded = true;
  }

  openBtn.addEventListener('click', function() { loadFleet(); });
  refreshBtn.addEventListener('click', function() { loadFleet(); });
  ecoSelect.addEventListener('change', function() { if (loaded) loadFleet(); });
})();
</script>
</body>
</html>"""


@app.get("/dashboard")
async def dashboard() -> HTMLResponse:
    return HTMLResponse(content=DASHBOARD_HTML, status_code=200)
