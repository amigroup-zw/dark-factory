
from __future__ import annotations

import copy
from typing import Any

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from .core import (
    ApiError,
    advisory_affects,
    advisory_view,
    body_hash,
    compute_token_index,
    deployment_view,
    empty_state,
    ensure_obj,
    err,
    exposure_view,
    fix_by_days,
    is_int,
    parse_version,
    reject_unknown_keys,
    require_day,
    require_nonempty_str,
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


# local alias
ApiError = err.__self__.__class__ if False else None
from .core import ApiError  # type: ignore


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


@app.get("/_test/export")
async def export_state() -> JSONResponse:
    snap = store.snapshot()
    snap.pop("token_index", None)
    return JSONResponse(status_code=200, content=snap)


@app.post("/_test/import")
async def import_state(request: Request) -> Response:
    raw = await request.body()
    body = parse_json_body(raw)
    obj = ensure_obj(body)
    required = {
        "version", "highest_day", "teams", "deployments", "feed_token", "scanner_token", "ops_token",
        "tokens_ever", "idempotency", "releases", "advisories", "scans", "plans", "exposures",
        "deployment_changes",
    }
    # accept documents produced by this service; allow missing deployment_changes for forward-compat? no, be strict on unknown but default missing only if absent
    # reject unknown keys
    reject_unknown_keys(obj, required)
    if "deployment_changes" not in obj:
        obj["deployment_changes"] = {}
    if obj.get("version") != 1:
        raise err(422, "validation_failed", "unsupported document version")
    if not is_int(obj.get("highest_day")) or obj["highest_day"] < 0:
        raise err(422, "validation_failed", "invalid highest_day")
    for k in ["teams", "deployments", "releases", "advisories", "scans", "plans", "exposures", "idempotency", "deployment_changes"]:
        if not isinstance(obj.get(k), dict):
            raise err(422, "validation_failed", f"{k} must be object")
    if not isinstance(obj.get("tokens_ever"), list) or not all(isinstance(x, str) and x for x in obj["tokens_ever"]):
        raise err(422, "validation_failed", "tokens_ever invalid")
    for k in ["feed_token", "scanner_token", "ops_token"]:
        if not isinstance(obj.get(k), str) or not obj.get(k):
            raise err(422, "validation_failed", f"{k} invalid")
    for tid, t in obj["teams"].items():
        if not isinstance(t, dict):
            raise err(422, "validation_failed", "invalid team record")
        reject_unknown_keys(t, {"team_id", "token"})
        if t.get("team_id") != tid or not isinstance(t.get("token"), str) or not t["token"]:
            raise err(422, "validation_failed", "invalid team record")
        validate_id(tid, "team_id")
    team_ids = set(obj["teams"].keys())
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
        lsd = d.get("last_scan_day")
        if lsd is not None and (not is_int(lsd) or lsd < 0):
            raise err(422, "validation_failed", "invalid last_scan_day")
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
    new_state = copy.deepcopy(obj)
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
    reject_unknown_keys(o, {"package", "version", "day"})
    if "package" not in o:
        raise err(422, "validation_failed", "package is required")
    package = validate_name(o["package"], "package")
    if "version" not in o:
        raise err(422, "validation_failed", "version is required")
    version = version_str(o["version"], "version")
    day = require_day(o)
    return {"package": package, "version": version, "day": day}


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
        rk = f"{rel['package']}@{rel['version']}"
        if rk in st.setdefault("releases", {}):
            status = 409
            resp = {"error": {"code": "already_released", "message": "release already exists"}}
            store_idempotency(st, caller, key, "/releases", body, status, resp)
            return JSONResponse(status_code=status, content=resp)
        for existing in st.setdefault("releases", {}).values():
            if existing["package"] == rel["package"] and version_key(existing["version"]) > version_key(rel["version"]):
                status = 409
                resp = {"error": {"code": "newer_version_exists", "message": "newer version already released for package"}}
                store_idempotency(st, caller, key, "/releases", body, status, resp)
                return JSONResponse(status_code=status, content=resp)
        st["releases"][rk] = {"package": rel["package"], "version": rel["version"], "day": rel["day"]}
        status = 201
        resp = {"release": {"package": rel["package"], "version": rel["version"], "day": rel["day"]}}
        store_idempotency(st, caller, key, "/releases", body, status, resp)
        advance_highest_day(st, rel["day"], status)
        return JSONResponse(status_code=status, content=resp)
    return store.mutate(op)


def parse_advisory_body(obj: Any) -> dict[str, Any]:
    o = ensure_obj(obj)
    reject_unknown_keys(o, {"advisory_id", "package", "ranges", "severity", "likelihood", "day"})
    advisory_id = validate_id(require_nonempty_str(o, "advisory_id"), "advisory_id")
    package = validate_name(require_nonempty_str(o, "package"), "package")
    if "ranges" not in o or not isinstance(o["ranges"], list):
        raise err(422, "validation_failed", "ranges must be a list")
    if len(o["ranges"]) < 1 or len(o["ranges"]) > 10:
        raise err(422, "validation_failed", "ranges must have 1-10 items")
    ranges = [parse_range(r, f"ranges[{i}]") for i, r in enumerate(o["ranges"])]
    if "severity" not in o or not is_int(o["severity"]) or o["severity"] < 0 or o["severity"] > 100:
        raise err(422, "validation_failed", "severity must be integer 0-100")
    if "likelihood" not in o or not is_int(o["likelihood"]) or o["likelihood"] < 0 or o["likelihood"] > 1000:
        raise err(422, "validation_failed", "likelihood must be integer 0-1000")
    day = require_day(o)
    return {"advisory_id": advisory_id, "package": package, "ranges": ranges, "severity": o["severity"], "likelihood": o["likelihood"], "day": day}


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
        if aid not in st.setdefault("advisories", {}):
            # path id existence checked before body per ?4
            # But we need to be careful not to leak? it's 404 not_found.
            # Still must check auth/perm first (done).
            pass
        adv_exists = st.setdefault("advisories", {}).get(aid)
        if adv_exists is None:
            # check body? no, path id check comes before body
            # but to return 404 we can do it now
            # Need to parse? no.
            # However we should still reject malformed body? No - order says path ids before body.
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
            rk = f"{p['package']}@{p['version']}"
            if rk not in st.setdefault("releases", {}):
                status = 409
                resp = {"error": {"code": "unknown_release", "message": f"unknown release {rk}"}}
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




@app.get("/exposures")
async def get_exposures(request: Request, authorization: str | None = Header(default=None), deployment_id: str | None = None, limit: int = 100, after: str | None = None) -> JSONResponse:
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


def deployment_windows_include_for_day(st: dict[str, Any], dep: dict, day: int) -> bool:
    # apply latest change with day<=plan day
    changes = st.get("deployment_changes", {}).get(dep["deployment_id"], [])
    best = None
    for ch in changes:
        if ch["day"] <= day:
            if best is None or ch["day"] >= best["day"]:
                best = ch
    windows = best["windows"] if best is not None else dep.get("baseline_windows", dep.get("windows", []))
    return (day % 7) in set(windows)


def exposure_weight(st: dict[str, Any], dep: dict, adv: dict, exp: dict, day: int) -> int:
    criticality = get_criticality_for_day(st, dep, day)
    exploited_factor = 10 if (adv.get("exploited_day") is not None and adv.get("exploited_day") <= day) else 1
    overdue_factor = 5 if day > exp["fix_by"] else 1
    return criticality * adv["severity"] * exploited_factor * overdue_factor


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
            if not deployment_windows_include_for_day(st, dep, day):
                continue
            pkg_map = {p["package"]: p["version"] for p in dep.get("packages", [])}
            cur_ver = pkg_map.get(adv["package"])
            if cur_ver is None:
                continue
            if not advisory_affects(adv, adv["package"], cur_ver):
                continue
            closing_versions = []
            for rk, rel in st.setdefault("releases", {}).items():
                if rel["package"] != adv["package"]:
                    continue
                rv = rel["version"]
                if version_key(rv) <= version_key(cur_ver):
                    continue
                if not advisory_affects(adv, adv["package"], rv):
                    closing_versions.append(rv)
            if not closing_versions:
                continue
            closing_versions.sort(key=version_key)
            w = exposure_weight(st, dep, adv, e, day)
            candidates.append({
                "weight": w,
                "deployment_id": dep["deployment_id"],
                "advisory_id": adv["advisory_id"],
                "package": adv["package"],
                "target_version": closing_versions[0],
            })
        candidates.sort(key=lambda x: (-x["weight"], x["deployment_id"], x["advisory_id"]))

        upgrades = []
        used = set()
        for c in candidates:
            if len(upgrades) >= slots:
                break
            k2 = (c["deployment_id"], c["package"])
            if k2 in used:
                continue
            upgrades.append({"deployment_id": c["deployment_id"], "package": c["package"], "version": c["target_version"]})
            used.add(k2)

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
