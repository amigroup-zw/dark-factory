from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable

VERSION_RE = re.compile(r"^(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message

def err(status: int, code: str, message: str) -> ApiError:
    return ApiError(status, code, message)

def is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)

def parse_version(v: Any, field: str) -> tuple[int, int, int]:
    if not isinstance(v, str) or not VERSION_RE.match(v):
        raise err(422, "validation_failed", f"{field} must be MAJOR.MINOR.PATCH")
    a, b, c = v.split(".")
    return (int(a), int(b), int(c))

def version_key(v: str) -> tuple[int, int, int]:
    return parse_version(v, "version")

def version_lt(a: str, b: str) -> bool:
    return parse_version(a, "version") < parse_version(b, "version")

def version_str(v: Any, field: str) -> str:
    parse_version(v, field)
    return v

def validate_name(v: Any, field: str = "package") -> str:
    if not isinstance(v, str) or not NAME_RE.match(v):
        raise err(422, "validation_failed", f"{field} invalid")
    return v

def validate_id(v: Any, field: str) -> str:
    if not isinstance(v, str) or not ID_RE.match(v):
        raise err(422, "validation_failed", f"{field} invalid")
    return v

def ensure_obj(v: Any, ctx: str = "body") -> dict[str, Any]:
    if not isinstance(v, dict):
        raise err(422, "validation_failed", f"{ctx} must be an object")
    return v

def reject_unknown_keys(obj: dict[str, Any], allowed: set[str], ctx: str = "body") -> None:
    extra = set(obj.keys()) - allowed
    if extra:
        raise err(422, "validation_failed", f"unknown field in {ctx}: {sorted(extra)[0]}")

def require_str(obj: dict[str, Any], key: str, ctx: str = "body") -> str:
    if key not in obj:
        raise err(422, "validation_failed", f"{ctx}.{key} is required")
    v = obj[key]
    if not isinstance(v, str):
        raise err(422, "validation_failed", f"{ctx}.{key} must be a string")
    return v

def require_nonempty_str(obj: dict[str, Any], key: str, ctx: str = "body") -> str:
    v = require_str(obj, key, ctx)
    if v == "":
        raise err(422, "validation_failed", f"{ctx}.{key} must not be empty")
    return v

def require_int(obj: dict[str, Any], key: str, ctx: str = "body") -> int:
    if key not in obj:
        raise err(422, "validation_failed", f"{ctx}.{key} is required")
    v = obj[key]
    if not is_int(v):
        raise err(422, "validation_failed", f"{ctx}.{key} must be an integer")
    return v

def require_day(obj: dict[str, Any]) -> int:
    day = require_int(obj, "day")
    if day < 0:
        raise err(422, "validation_failed", "day must be >= 0")
    return day

def canonical_json(body: Any) -> str:
    return json.dumps(body, separators=(",", ":"), sort_keys=True, ensure_ascii=False)

def body_hash(body: Any) -> str:
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def empty_state() -> dict[str, Any]:
    return {
        "version": 1,
        "highest_day": 0,
        "teams": {},  # team_id -> {team_id, token}
        "deployments": {},  # deployment_id -> record
        "feed_token": None,
        "scanner_token": None,
        "ops_token": None,
        "token_index": {},
        "tokens_ever": [],
        "idempotency": {},
        "releases": {},      # key "pkg@ver" -> record
        "advisories": {},    # advisory_id -> record
        "scans": {},
        "plans": {},         # day(str) -> plan
        "exposures": {},     # exposure_id -> record
        "deployment_changes": {},  # deployment_id -> [{day,criticality,windows}]
    }


def compute_token_index(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    idx: dict[str, dict[str, Any]] = {}
    ft = state.get("feed_token")
    if ft:
        idx[ft] = {"kind": "feed", "caller_id": "feed"}
    st = state.get("scanner_token")
    if st:
        idx[st] = {"kind": "scanner", "caller_id": "scanner"}
    ot = state.get("ops_token")
    if ot:
        idx[ot] = {"kind": "ops", "caller_id": "ops"}
    for tid, t in state.get("teams", {}).items():
        tok = t.get("token")
        if tok:
            idx[tok] = {"kind": "team", "team_id": tid, "caller_id": f"team:{tid}"}
    return idx


def in_range(version: str, rng: dict) -> bool:
    v = version_key(version)
    intro = rng.get('introduced')
    fixed = rng.get('fixed')
    if intro is not None and v < version_key(intro):
        return False
    if fixed is not None and not (v < version_key(fixed)):
        return False
    return True


def advisory_affects(advisory: dict, package: str, version: str) -> bool:
    if advisory.get('package') != package:
        return False
    for rng in advisory.get('ranges', []):
        if in_range(version, rng):
            return True
    return False


def fix_by_days(severity: int) -> int:
    if severity >= 90:
        return 7
    if severity >= 70:
        return 30
    if severity >= 40:
        return 90
    return 180


def is_open_exposure(exp: dict) -> bool:
    return exp.get('closed_day') is None


def exposure_view(exp: dict, highest_day: int) -> dict:
    return {
        'deployment_id': exp['deployment_id'],
        'advisory_id': exp['advisory_id'],
        'package': exp['package'],
        'version': exp['version'],
        'opened_day': exp['opened_day'],
        'fix_by': exp['fix_by'],
        'exploited': bool(exp.get('exploited', False)),
        'overdue': highest_day > exp['fix_by'],
    }


def deployment_view(dep: dict) -> dict:
    pkgs = sorted(dep.get('packages', []), key=lambda x: x['package'])
    return {
        'deployment_id': dep['deployment_id'],
        'team_id': dep['team_id'],
        'criticality': dep['criticality'],
        'windows': list(dep['windows']),
        'packages': [{'package': p['package'], 'version': p['version']} for p in pkgs],
        'last_scan_day': dep.get('last_scan_day'),
    }


def advisory_view(adv: dict) -> dict:
    return {
        'advisory_id': adv['advisory_id'],
        'package': adv['package'],
        'ranges': [{'introduced': r['introduced'], 'fixed': r['fixed']} for r in adv['ranges']],
        'severity': adv['severity'],
        'likelihood': adv['likelihood'],
        'published_day': adv['published_day'],
        'exploited_day': adv.get('exploited_day'),
    }
