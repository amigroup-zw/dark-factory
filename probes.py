"""Generic black-box probes for a built service.

These check properties almost every stateful HTTP service spec asks for,
without knowing anything about the domain: it answers under concurrency
inside a latency budget, state survives a hard kill and restart, a
repeated request with the same retry key replays instead of duplicating,
unknown callers are refused, and malformed or over-specified bodies are
rejected rather than crashing or being silently accepted.

Each probe takes plain request descriptions derived from the job text by
the caller, so the equipment stays generic: the spec says what to send,
the probe says what must hold.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import pathlib
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).parent
WORKSPACE = ROOT / "workspace"


def request(port: int, method: str, path: str, body=None,
            headers: dict | None = None, timeout: float = 5.0):
    """One HTTP request. Returns (status, parsed_json_or_text, seconds)."""
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode()
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data,
                                 method=method, headers=hdrs)
    start = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw, status = exc.read(), exc.code
    elapsed = time.time() - start
    try:
        return status, json.loads(raw or b"null"), elapsed
    except (json.JSONDecodeError, UnicodeDecodeError):
        return status, raw.decode("utf-8", "replace"), elapsed


class Service:
    """Start app.py from a workspace on a port; hard-kill on stop."""

    def __init__(self, workspace: pathlib.Path = WORKSPACE, port: int = 8791,
                 env_extra: dict | None = None):
        self.workspace = pathlib.Path(workspace)
        self.port = port
        self.env_extra = env_extra or {}
        self.proc: subprocess.Popen | None = None

    def start(self, wait_s: float = 20.0) -> bool:
        env = {"PATH": "/usr/bin:/bin", "PORT": str(self.port), **self.env_extra}
        self.proc = subprocess.Popen(
            [sys.executable, "app.py"], cwd=self.workspace, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.time() + wait_s
        while time.time() < deadline:
            if self.proc.poll() is not None:
                return False
            try:
                status, _, _ = request(self.port, "GET", "/health", timeout=2)
                if status == 200:
                    return True
            except Exception:
                pass
            time.sleep(0.25)
        return False

    def hard_kill(self) -> None:
        """SIGKILL: no shutdown hooks, like a container being stopped cold."""
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait(timeout=10)
        self.proc = None

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                self.hard_kill()
        self.proc = None


def concurrency_probe(port: int, path: str = "/health", workers: int = 50,
                      budget_s: float = 1.0) -> tuple[bool, str]:
    """`workers` simultaneous requests; all must answer within budget."""
    def one(_):
        try:
            status, _, elapsed = request(port, "GET", path, timeout=budget_s + 5)
            return status, elapsed
        except Exception as exc:  # connection refused, timeout, reset
            return None, str(exc)

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, range(workers)))
    bad = [r for r in results if r[0] is None or r[0] >= 500]
    slow = [r for r in results if isinstance(r[1], float) and r[1] > budget_s]
    worst = max((r[1] for r in results if isinstance(r[1], float)), default=0.0)
    ok = not bad and not slow
    return ok, (f"{workers} concurrent GET {path}: {len(results) - len(bad)} answered, "
                f"{len(slow)} over {budget_s}s, worst {worst:.3f}s")


def restart_persistence_probe(workspace: pathlib.Path, port: int,
                              write: tuple, read: tuple) -> tuple[bool, str]:
    """Write, SIGKILL, restart on the same workspace, read must still hold.

    write/read are (method, path, body, headers). The read response after
    restart must equal the read response before the kill.
    """
    svc = Service(workspace, port)
    if not svc.start():
        return False, "service did not become healthy (first start)"
    try:
        w_status, _, _ = request(port, *write)
        if w_status >= 500:
            return False, f"write before restart returned {w_status}"
        before = request(port, *read)[:2]
    finally:
        svc.hard_kill()
    if not svc.start():
        return False, "service did not become healthy after hard kill"
    try:
        after = request(port, *read)[:2]
    finally:
        svc.stop()
    ok = before == after
    return ok, f"state {'survived' if ok else 'CHANGED across'} hard kill+restart: {before!r} -> {after!r}"


def replay_probe(port: int, method: str, path: str, body,
                 headers: dict | None = None,
                 key_header: str = "Idempotency-Key") -> tuple[bool, str]:
    """Same retry key + same body replays; same key + other body conflicts."""
    hdrs = {**(headers or {}), key_header: "probe-replay-key-1"}
    first = request(port, method, path, body, hdrs)[:2]
    second = request(port, method, path, body, hdrs)[:2]
    if first != second:
        return False, f"replay differed: {first!r} vs {second!r}"
    other_body = dict(body) if isinstance(body, dict) else {"probe": "different"}
    other_body["__probe_different__"] = True
    third_status, _, _ = request(port, method, path, other_body, hdrs)
    if third_status < 400:
        return False, f"same key with different body was accepted ({third_status})"
    return True, f"replay identical ({first[0]}), key reuse with new body refused ({third_status})"


def auth_probe(port: int, method: str, path: str, body=None) -> tuple[bool, str]:
    """No credentials and bogus credentials must not succeed."""
    notes, ok = [], True
    for label, hdrs in [("no token", {}),
                        ("bogus token", {"Authorization": "Bearer probe-bogus-token"})]:
        status, _, _ = request(port, method, path, body, hdrs)
        notes.append(f"{label} -> {status}")
        if status < 400:
            ok = False
    return ok, "; ".join(notes)


def strict_validation_probe(port: int, method: str, path: str, valid_body: dict,
                            headers: dict | None = None) -> tuple[bool, str]:
    """Unknown fields, wrong types and malformed JSON must be 4xx, never 5xx
    and never silently accepted where the spec names exact fields."""
    notes, ok = [], True
    cases = [
        ("unknown field", {**valid_body, "__probe_unknown__": 1}),
        ("malformed json", b"{not json"),
        ("list body", b"[1,2,3]"),
        ("empty body", b""),
    ]
    for i, (label, body) in enumerate(cases):
        hdrs = dict(headers or {})
        for k in list(hdrs):
            if k.lower() == "idempotency-key":
                hdrs[k] = f"{hdrs[k]}-{i}"  # fresh key: test validation, not replay
        status, _, _ = request(port, method, path, body, hdrs)
        notes.append(f"{label} -> {status}")
        if status >= 500 or status < 400:
            ok = False
    return ok, "; ".join(notes)


def workspace_probes(workspace: pathlib.Path = WORKSPACE, port: int = 8791,
                     stage: str = "") -> tuple[bool, str]:
    """The always-on generic gate: health under concurrency + latency.

    Domain-shaped probes (replay/auth/strict/restart) need request shapes
    from the job text, so the checker invokes those separately when the
    spec names the relevant behaviour.
    """
    if not (pathlib.Path(workspace) / "app.py").exists():
        return True, "no app.py to probe"
    svc = Service(workspace, port)
    if not svc.start():
        return False, "service did not become healthy for probes"
    try:
        ok, note = concurrency_probe(port)
        return ok, note
    finally:
        svc.stop()
