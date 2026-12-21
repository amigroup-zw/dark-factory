from __future__ import annotations
from typing import Any
from .core import (
    err, is_int, version_key, in_range, advisory_affects, fix_by_days,
    same_version, find_release, validate_ecosystem, normalize_ecosystem,
    validate_name, version_str, ensure_obj, reject_unknown_keys,
)


def parse_range(obj: Any, ecosystem: str, ctx: str) -> dict:
    if not isinstance(obj, dict):
        raise err(422, "validation_failed", f"{ctx} must be object")
    allowed = {"introduced", "fixed"}
    extra = set(obj.keys()) - allowed
    if extra:
        raise err(422, "validation_failed", f"unknown field in {ctx}: {sorted(extra)[0]}")
    if "introduced" not in obj or "fixed" not in obj:
        raise err(422, "validation_failed", f"{ctx} must include introduced and fixed")
    intro = obj["introduced"]
    fixed = obj["fixed"]
    if intro is not None:
        if not isinstance(intro, str):
            raise err(422, "validation_failed", f"{ctx}.introduced must be version or null")
        version_str(intro, ecosystem, f"{ctx}.introduced")
    if fixed is not None:
        if not isinstance(fixed, str):
            raise err(422, "validation_failed", f"{ctx}.fixed must be version or null")
        version_str(fixed, ecosystem, f"{ctx}.fixed")
    if intro is not None and fixed is not None:
        if not (version_key(intro, ecosystem) < version_key(fixed, ecosystem)):
            raise err(422, "validation_failed", f"{ctx}.introduced must be older than fixed")
    return {"introduced": intro, "fixed": fixed}


def validate_packages_list(pkgs: Any, ctx: str = "packages") -> list[dict]:
    if not isinstance(pkgs, list):
        raise err(422, "validation_failed", f"{ctx} must be a list")
    out = []
    seen = set()
    for i, p in enumerate(pkgs):
        if not isinstance(p, dict):
            raise err(422, "validation_failed", f"{ctx}[{i}] must be object")
        extra = set(p.keys()) - {"package", "version", "ecosystem"}
        if extra:
            raise err(422, "validation_failed", f"unknown field in {ctx}[{i}]: {sorted(extra)[0]}")
        if "package" not in p or "version" not in p:
            raise err(422, "validation_failed", f"{ctx}[{i}] requires package and version")
        ecosystem = normalize_ecosystem(p, "ecosystem")
        name = validate_name(p["package"], "package")
        ver = version_str(p["version"], ecosystem, "version")
        k = (ecosystem, name)
        if k in seen:
            raise err(422, "validation_failed", "duplicate package in packages")
        seen.add(k)
        out.append({"ecosystem": ecosystem, "package": name, "version": ver})
    return out


def exposure_is_open_for(state: dict, deployment_id: str, advisory_id: str) -> dict | None:
    exps = state.setdefault("exposures", {})
    for e in exps.values():
        if e["deployment_id"] == deployment_id and e["advisory_id"] == advisory_id and e.get("closed_day") is None:
            return e
    return None


def make_exposure_id(deployment_id: str, advisory_id: str, opened_day: int) -> str:
    return f"{deployment_id}|{advisory_id}|{opened_day}"


def ensure_exposure_open(state: dict, deployment: dict, advisory: dict, version: str, day: int) -> None:
    dep_id = deployment["deployment_id"]
    adv_id = advisory["advisory_id"]
    existing = exposure_is_open_for(state, dep_id, adv_id)
    if existing is not None:
        existing["version"] = version
        existing["ecosystem"] = advisory.get("ecosystem", "plain")
        existing["package"] = advisory["package"]
        existing["exploited"] = advisory.get("exploited_day") is not None
        return
    eid = make_exposure_id(dep_id, adv_id, day)
    if eid in state.setdefault("exposures", {}):
        n = 2
        while f"{eid}#{n}" in state["exposures"]:
            n += 1
        eid = f"{eid}#{n}"
    state["exposures"][eid] = {
        "exposure_id": eid,
        "deployment_id": dep_id,
        "advisory_id": adv_id,
        "ecosystem": advisory.get("ecosystem", "plain"),
        "package": advisory["package"],
        "version": version,
        "opened_day": day,
        "fix_by": day + fix_by_days(advisory["severity"]),
        "exploited": advisory.get("exploited_day") is not None,
        "closed_day": None,
    }


def close_exposure_if_open(state: dict, deployment_id: str, advisory_id: str, day: int) -> None:
    existing = exposure_is_open_for(state, deployment_id, advisory_id)
    if existing is not None:
        existing["closed_day"] = day


def recompute_exposures_for_deployment(state: dict, deployment: dict, day: int) -> None:
    dep_id = deployment["deployment_id"]
    pkg_map = {(p.get("ecosystem", "plain"), p["package"]): p["version"] for p in deployment.get("packages", [])}
    # close exposures that no longer hold
    for e in state.setdefault("exposures", {}).values():
        if e["deployment_id"] != dep_id or e.get("closed_day") is not None:
            continue
        adv = state.get("advisories", {}).get(e["advisory_id"])
        if adv is None:
            e["closed_day"] = day
            continue
        eco = adv.get("ecosystem", "plain")
        ver = pkg_map.get((eco, adv["package"]))
        if ver is None or not advisory_affects(adv, eco, adv["package"], ver):
            e["closed_day"] = day
        else:
            e["version"] = ver
            e["ecosystem"] = eco
            e["exploited"] = adv.get("exploited_day") is not None
    # open exposures that now hold
    for adv in state.get("advisories", {}).values():
        eco = adv.get("ecosystem", "plain")
        ver = pkg_map.get((eco, adv["package"]))
        if ver is None:
            continue
        if advisory_affects(adv, eco, adv["package"], ver):
            ensure_exposure_open(state, deployment, adv, ver, day)


def recompute_exposures_for_advisory(state: dict, advisory: dict, day: int) -> None:
    adv = advisory
    eco = adv.get("ecosystem", "plain")
    for dep in state.get("deployments", {}).values():
        pkg_map = {(p.get("ecosystem", "plain"), p["package"]): p["version"] for p in dep.get("packages", [])}
        ver = pkg_map.get((eco, adv["package"]))
        if ver is None:
            continue
        if advisory_affects(adv, eco, adv["package"], ver):
            ensure_exposure_open(state, dep, adv, ver, day)
        else:
            close_exposure_if_open(state, dep["deployment_id"], adv["advisory_id"], day)


def mark_advisory_exploited_on_exposures(state: dict, advisory_id: str) -> None:
    for e in state.setdefault("exposures", {}).values():
        if e["advisory_id"] == advisory_id and e.get("closed_day") is None:
            e["exploited"] = True
