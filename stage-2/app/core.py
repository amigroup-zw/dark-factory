from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable

PLAIN_VERSION_RE = re.compile(r"^(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
ECOSYSTEMS = {"plain", "wren", "heron", "crane"}

WREN_NUM_RE = re.compile(r"^(0|[1-9]\d{0,8})$")
WREN_IDENT_RE = re.compile(r"^[0-9A-Za-z-]+$")
WREN_CORE_RE = re.compile(
    r"^(?P<maj>0|[1-9]\d{0,8})\.(?P<min>0|[1-9]\d{0,8})\.(?P<pat>0|[1-9]\d{0,8})"
    r"(?P<pre>-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?P<build>\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)

HERON_EPOCH_RE = re.compile(r"^(?:(?P<epoch>0|[1-9]\d{0,8})!)?(?P<rest>.+)$")
HERON_RELEASE_RE = re.compile(r"^(?:0|[1-9]\d{0,8})(?:\.(?:0|[1-9]\d{0,8})){0,4}$")
HERON_SUFFIX_RE = re.compile(r"^(?P<kind>a|b|rc|\.post|\.dev)(?P<num>0|[1-9]\d{0,8})$")

CRANE_EPOCH_RE = re.compile(r"^(?:(?P<epoch>0|[1-9]\d{0,8}):)?(?P<rest>.+)$")
CRANE_CHAR_RE = re.compile(r"^[0-9A-Za-z.+~]+$")
CRANE_DIGIT_RUN_RE = re.compile(r"\d+")

class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message

def err(status: int, code: str, message: str) -> ApiError:
    return ApiError(status, code, message)

def is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)

def validate_ecosystem(v: Any, field: str = "ecosystem") -> str:
    if not isinstance(v, str) or v not in ECOSYSTEMS:
        raise err(422, "validation_failed", f"{field} must be one of plain,wren,heron,crane")
    return v

def normalize_ecosystem(obj: dict[str, Any], field: str = "ecosystem") -> str:
    if field not in obj:
        return "plain"
    return validate_ecosystem(obj[field], field)

def _check_version_len(v: str, field: str) -> None:
    if len(v) > 64:
        raise err(422, "validation_failed", f"{field} must be at most 64 characters")

def _parse_plain(v: str, field: str) -> tuple:
    m = PLAIN_VERSION_RE.match(v)
    if not m:
        raise err(422, "validation_failed", f"{field} must be a valid plain version")
    return ("plain", int(m.group(1)), int(m.group(2)), int(m.group(3)))

def _parse_wren_ident(ident: str, field: str) -> tuple:
    if not ident or not WREN_IDENT_RE.match(ident):
        raise err(422, "validation_failed", f"{field} must be a valid wren version")
    if ident.isdigit():
        if not WREN_NUM_RE.match(ident):
            raise err(422, "validation_failed", f"{field} must be a valid wren version")
        return (0, int(ident), ident)
    return (1, ident, ident)

def _parse_wren(v: str, field: str) -> tuple:
    m = WREN_CORE_RE.match(v)
    if not m:
        raise err(422, "validation_failed", f"{field} must be a valid wren version")
    maj = int(m.group("maj"))
    min_ = int(m.group("min"))
    pat = int(m.group("pat"))
    pre_raw = m.group("pre")
    pre = None
    if pre_raw:
        pre_idents = pre_raw[1:].split(".")
        pre = tuple(_parse_wren_ident(x, field) for x in pre_idents)
    # build metadata parsed for validity but ignored in ordering
    build_raw = m.group("build")
    if build_raw:
        for ident in build_raw[1:].split("."):
            if not ident or not WREN_IDENT_RE.match(ident):
                raise err(422, "validation_failed", f"{field} must be a valid wren version")
    # pre-release presence: versions without pre-release are newer than one with pre-release
    has_pre = pre is not None
    pre_rank = 1 if not has_pre else 0
    return ("wren", maj, min_, pat, pre_rank, pre)

def _parse_heron(v: str, field: str) -> tuple:
    m = HERON_EPOCH_RE.match(v)
    if not m:
        raise err(422, "validation_failed", f"{field} must be a valid heron version")
    epoch = int(m.group("epoch") or "0")
    rest = m.group("rest")
    candidates = []
    if HERON_RELEASE_RE.match(rest):
        candidates.append((rest, None))
    for kind in (".post", ".dev", "rc", "a", "b"):
        idx = rest.rfind(kind)
        if idx <= 0:
            continue
        rel = rest[:idx]
        suf = rest[idx:]
        if not HERON_RELEASE_RE.match(rel):
            continue
        sm = HERON_SUFFIX_RE.match(suf)
        if not sm:
            continue
        candidates.append((rel, (sm.group("kind"), int(sm.group("num")))))
    parsed = []
    for rel, suf in candidates:
        parts = tuple(int(x) for x in rel.split("."))
        if len(parts) < 1 or len(parts) > 5:
            continue
        parsed.append((parts, suf))
    uniq = []
    for p in parsed:
        if p not in uniq:
            uniq.append(p)
    if len(uniq) != 1:
        raise err(422, "validation_failed", f"{field} must be a valid heron version")
    parts, suf = uniq[0]
    suffix_order = {".dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, ".post": 5}
    suf_key = (suffix_order[None], 0) if suf is None else (suffix_order[suf[0]], suf[1])
    return ("heron", epoch, parts, suf_key)

def _crane_non_digit_key(s: str) -> tuple:
    # compare character by character. In this order, ~ is older than end of run, which is older than any letter;
    # letters are older than ., which is older than +. Letters compare as strings.
    # end-of-run is represented by sentinel (1,'') and must compare between '~' (0, '~') and letters (2, letter).
    out = []
    for c in s:
        if c == "~":
            out.append((0, c))
        elif c.isalpha():
            out.append((2, c))
        elif c == ".":
            out.append((3, c))
        elif c == "+":
            out.append((4, c))
        else:
            out.append((5, c))
    out.append((1, ""))  # end of run
    return tuple(out)

def _crane_part_key(part: str, field: str) -> tuple:
    # split into alternating non-digit, digit runs from left
    items = []
    i = 0
    n = len(part)
    # must start with non-digit run (possibly empty) then digit run etc.
    while i < n:
        # non-digit run
        j = i
        while j < n and not part[j].isdigit():
            j += 1
        nd = part[i:j]
        # digit run
        k = j
        while k < n and part[k].isdigit():
            k += 1
        dr = part[j:k]
        # validate digit run length
        if dr and len(dr) > 9:
            raise err(422, "validation_failed", f"{field} must be a valid crane version")
        num = int(dr) if dr else 0
        items.append(("nd", nd, _crane_non_digit_key(nd)))
        items.append(("d", num))
        i = k
    if n == 0:
        items.append(("nd", "", _crane_non_digit_key("")))
        items.append(("d", 0))
    # ensure trailing structure exists? splitting naturally produces pairs
    return tuple(items)

def _parse_crane(v: str, field: str) -> tuple:
    m = CRANE_EPOCH_RE.match(v)
    if not m:
        raise err(422, "validation_failed", f"{field} must be a valid crane version")
    epoch = int(m.group("epoch") or "0")
    rest = m.group("rest")
    if not rest:
        raise err(422, "validation_failed", f"{field} must be a valid crane version")
    # upstream-revision split: revision is after last '-'? spec: "optional - and a revision"
    # upstream starts with digit. revision chars same set. if there is '-' we split on last '-'? 
    # but '-' not allowed in char set except as separator? char set is 0-9A-Za-z.+~ ; '-' not listed!
    # so revision separator '-' means split on '-' that is separator; but '-' not in allowed chars for parts.
    # That means upstream/revision may not contain '-'.
    if "-" in rest:
        # split on last '-' to allow? but need to be careful; only one revision separator.
        # Actually spec says "then an upstream part, then optionally - and a revision"
        # and charsets are 0-9A-Za-z.+~ for upstream and revision. So '-' only separator.
        up, rev = rest.rsplit("-", 1)
        if rev == "":
            raise err(422, "validation_failed", f"{field} must be a valid crane version")
    else:
        up, rev = rest, "0"
    if not up or not up[0].isdigit():
        raise err(422, "validation_failed", f"{field} must be a valid crane version")
    if not CRANE_CHAR_RE.match(up) or not CRANE_CHAR_RE.match(rev):
        raise err(422, "validation_failed", f"{field} must be a valid crane version")
    # validate digit run lengths <=9
    for run in CRANE_DIGIT_RUN_RE.findall(up):
        if len(run) > 9:
            raise err(422, "validation_failed", f"{field} must be a valid crane version")
    for run in CRANE_DIGIT_RUN_RE.findall(rev):
        if len(run) > 9:
            raise err(422, "validation_failed", f"{field} must be a valid crane version")
    return ("crane", epoch, _crane_part_key(up, field), _crane_part_key(rev, field))


def parse_version(v: Any, ecosystem: str, field: str = "version") -> tuple:
    if not isinstance(v, str):
        raise err(422, "validation_failed", f"{field} must be a string")
    _check_version_len(v, field)
    if ecosystem == "plain":
        return _parse_plain(v, field)
    if ecosystem == "wren":
        return _parse_wren(v, field)
    if ecosystem == "heron":
        return _parse_heron(v, field)
    if ecosystem == "crane":
        return _parse_crane(v, field)
    raise err(422, "validation_failed", "ecosystem must be one of plain,wren,heron,crane")

def version_str(v: Any, ecosystem: str, field: str = "version") -> str:
    parse_version(v, ecosystem, field)
    return v

def version_key(v: str, ecosystem: str) -> tuple:
    return parse_version(v, ecosystem, "version")

def version_lt(a: str, b: str, ecosystem: str) -> bool:
    return version_key(a, ecosystem) < version_key(b, ecosystem)

def version_eq(a: str, b: str, ecosystem: str) -> bool:
    # same version when neither is older than the other
    ka = version_key(a, ecosystem)
    kb = version_key(b, ecosystem)
    return not (ka < kb) and not (kb < ka)

def same_version(a: str, b: str, ecosystem: str) -> bool:
    return version_eq(a, b, ecosystem)

def version_cmp(a: str, b: str, ecosystem: str) -> int:
    ka = version_key(a, ecosystem)
    kb = version_key(b, ecosystem)
    if ka < kb:
        return -1
    if kb < ka:
        return 1
    return 0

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
        "version": 2,
        "highest_day": 0,
        "teams": {},  # team_id -> {team_id, token}
        "deployments": {},  # deployment_id -> record
        "feed_token": None,
        "scanner_token": None,
        "ops_token": None,
        "token_index": {},
        "tokens_ever": [],
        "idempotency": {},
        "releases": {},      # key "eco|pkg|versiontext-hash?" -> record
        "advisories": {},    # advisory_id -> record
        "scans": {},
        "plans": {},         # day(str) -> plan
        "exposures": {},     # exposure_id -> record
        "deployment_changes": {},  # deployment_id -> [{day,criticality,windows}]
        "yanks": {},         # key "eco|pkg|release_version_text_or_key" -> yank record
        "freezes": [],       # list of freeze records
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


def in_range(version: str, rng: dict, ecosystem: str) -> bool:
    v = version_key(version, ecosystem)
    intro = rng.get('introduced')
    fixed = rng.get('fixed')
    if intro is not None and v < version_key(intro, ecosystem):
        return False
    if fixed is not None and not (v < version_key(fixed, ecosystem)):
        return False
    return True


def advisory_affects(advisory: dict, ecosystem: str, package: str, version: str) -> bool:
    if advisory.get('ecosystem', 'plain') != ecosystem:
        return False
    if advisory.get('package') != package:
        return False
    for rng in advisory.get('ranges', []):
        if in_range(version, rng, ecosystem):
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
        'ecosystem': exp.get('ecosystem', 'plain'),
        'package': exp['package'],
        'version': exp['version'],
        'opened_day': exp['opened_day'],
        'fix_by': exp['fix_by'],
        'exploited': bool(exp.get('exploited', False)),
        'overdue': highest_day > exp['fix_by'],
    }


def deployment_view(dep: dict) -> dict:
    pkgs = list(dep.get('packages', []))
    pkgs.sort(key=lambda x: (x.get('ecosystem', 'plain'), x['package']))
    return {
        'deployment_id': dep['deployment_id'],
        'team_id': dep['team_id'],
        'criticality': dep['criticality'],
        'windows': list(dep['windows']),
        'packages': [
            {'ecosystem': p.get('ecosystem', 'plain'), 'package': p['package'], 'version': p['version']}
            for p in pkgs
        ],
        'last_scan_day': dep.get('last_scan_day'),
    }


def advisory_view(adv: dict) -> dict:
    return {
        'advisory_id': adv['advisory_id'],
        'ecosystem': adv.get('ecosystem', 'plain'),
        'package': adv['package'],
        'ranges': [{'introduced': r['introduced'], 'fixed': r['fixed']} for r in adv['ranges']],
        'severity': adv['severity'],
        'likelihood': adv['likelihood'],
        'published_day': adv['published_day'],
        'exploited_day': adv.get('exploited_day'),
    }


def release_view(rel: dict) -> dict:
    return {
        'ecosystem': rel.get('ecosystem', 'plain'),
        'package': rel['package'],
        'version': rel['version'],
        'day': rel['day'],
    }


def pkg_key(ecosystem: str, package: str) -> str:
    return f"{ecosystem}\x00{package}"


def release_key(ecosystem: str, package: str, version: str) -> str:
    # store by canonicalized text identity? but "same version" means neither older than other.
    # we must detect duplicates by same-version semantics. Use a normalized key not possible for all ecosystems.
    # store as lookup list per package; but keep dict for compatibility. We'll use a special key scheme:
    # use ecosystem|package|version as exact text key but also check semantically.
    return f"{ecosystem}\x00{package}\x00{version}"


def find_release(state: dict[str, Any], ecosystem: str, package: str, version: str) -> dict | None:
    for rel in state.get('releases', {}).values():
        if rel.get('ecosystem', 'plain') == ecosystem and rel['package'] == package and same_version(rel['version'], version, ecosystem):
            return rel
    return None


def is_yanked(state: dict[str, Any], ecosystem: str, package: str, version: str) -> bool:
    for y in state.get('yanks', {}).values():
        if y.get('ecosystem', 'plain') == ecosystem and y['package'] == package and same_version(y['version'], version, ecosystem):
            return True
    return False


def yank_key(ecosystem: str, package: str, version: str) -> str:
    return f"{ecosystem}\x00{package}\x00{version}"


def freeze_matches_day(freeze: dict, day: int) -> bool:
    return freeze['from'] <= day <= freeze['until']


def deployment_is_frozen(state: dict[str, Any], deployment_id: str, day: int) -> bool:
    for fr in state.get('freezes', []):
        if fr['deployment_id'] == deployment_id and freeze_matches_day(fr, day):
            return True
    return False
