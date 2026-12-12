"""Deterministic harness: the LLM proposes files, the harness disposes.

No seat claims success. The harness writes builder files to a workspace,
runs acceptance commands, smoke-tests, commits per stage, and returns
exact evidence (including tracebacks) for the repair loop.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).parent
WORKSPACE = ROOT / "workspace"
EVIDENCE = ROOT / "evidence.jsonl"


def log_evidence(stage: str, kind: str, ok: bool, detail: str) -> None:
    entry = {"ts": time.time(), "stage": stage, "kind": kind, "ok": ok,
             "detail": detail[-2000:]}
    with EVIDENCE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def extract_files(answer: str) -> dict[str, str]:
    """FILE: path + fenced code block pairs from a builder reply."""
    files = {}
    for name, code in re.findall(
        r"FILE:\s*([\w./-]+)\s*\n```[a-z]*\n(.*?)```", answer, re.DOTALL
    ):
        safe = pathlib.PurePosixPath(name)
        if ".." in safe.parts or safe.is_absolute():
            continue
        files[str(safe)] = code
    return files


def write_files(files: dict[str, str]) -> list[str]:
    WORKSPACE.mkdir(exist_ok=True)
    written = []
    for name, code in files.items():
        path = WORKSPACE / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")
        written.append(name)
    return written


def run(cmd: list[str], timeout: int = 180) -> tuple[bool, str]:
    try:
        result = subprocess.run(cmd, cwd=WORKSPACE, capture_output=True,
                                text=True, timeout=timeout)
        return result.returncode == 0, (result.stdout + result.stderr)[-3000:]
    except Exception as exc:  # timeout, missing binary, ...
        return False, f"could not run {cmd}: {exc}"


def run_tests(stage: str = "") -> tuple[bool, str]:
    tests = sorted(WORKSPACE.glob("test_*.py")) if WORKSPACE.exists() else []
    if not tests:
        return True, "no workspace tests"
    ok, out = run([sys.executable, "-m", "pytest", "-q"]
                  + [t.name for t in tests])
    log_evidence(stage, "pytest", ok, out)
    return ok, out


def smoke_http(port: int = 8765, path: str = "/health",
               stage: str = "") -> tuple[bool, str]:
    """Start app.py, hit a path, stop it. Stdlib services only."""
    app = WORKSPACE / "app.py"
    if not app.exists():
        return True, "no app.py to smoke-test"
    proc = subprocess.Popen(
        [sys.executable, "app.py"], cwd=WORKSPACE,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env={"PATH": "/usr/bin:/bin", "PORT": str(port)},
    )
    try:
        import urllib.request
        deadline = time.time() + 15
        last = ""
        while time.time() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read() if proc.stdout else ""
                log_evidence(stage, "smoke", False, out)
                return False, f"app exited early:\n{out[-2000:]}"
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}{path}", timeout=2) as r:
                    body = r.read()[:500].decode("utf-8", "replace")
                    log_evidence(stage, "smoke", True, f"{r.status} {body}")
                    return True, f"GET {path} -> {r.status} {body}"
            except Exception as exc:
                last = str(exc)
                time.sleep(0.5)
        log_evidence(stage, "smoke", False, last)
        return False, f"smoke timed out: {last}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def offline_container_check(stage: str = "") -> tuple[bool, str]:
    """Clean container, no network: the disqualifier gate."""
    dockerfile = WORKSPACE / "Dockerfile"
    if not dockerfile.exists():
        return True, "no Dockerfile in workspace"
    ok, out = run(["docker", "build", "-t", "factory-check", "."],
                  timeout=600)
    if not ok:
        log_evidence(stage, "docker-build", False, out)
        return False, f"docker build failed:\n{out}"
    ok, out = run(["docker", "run", "--rm", "--network", "none",
                   "factory-check", "python", "-c", "print('ok')"],
                  timeout=120)
    log_evidence(stage, "docker-offline", ok, out)
    return ok, out


def commit_stage(stage: str, summary: str) -> str:
    if not (WORKSPACE / ".git").exists():
        run(["git", "init", "-q"])
        run(["git", "config", "user.email", "factory@local"])
        run(["git", "config", "user.name", "dark-factory"])
    run(["git", "add", "-A"])
    ok, out = run(["git", "commit", "-q", "-m",
                   f"stage {stage}: {summary}"])
    return out if ok else f"commit skipped: {out[-300:]}"


def verify_stage(stage: str, answer: str) -> tuple[bool, str]:
    """Full deterministic gate for a builder reply. Returns (ok, evidence)."""
    files = extract_files(answer)
    if not files:
        return False, "builder produced no FILE: blocks"
    written = write_files(files)
    notes = [f"wrote {written}"]
    ok, out = run_tests(stage)
    notes.append(f"pytest {'PASS' if ok else 'FAIL'}:\n{out}")
    if not ok:
        return False, "\n".join(notes)
    ok, out = smoke_http(stage=stage)
    notes.append(f"smoke {'PASS' if ok else 'FAIL'}: {out}")
    if not ok:
        return False, "\n".join(notes)
    commit_stage(stage, "verified by harness")
    return True, "\n".join(notes)


def adversarial_probe(port: int = 8766, stage: str = "") -> tuple[bool, str]:
    """Checker adversary: unknown routes and malformed input must not 500."""
    app = WORKSPACE / "app.py"
    if not app.exists():
        return True, "no app.py to probe"
    proc = subprocess.Popen(
        [sys.executable, "app.py"], cwd=WORKSPACE,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env={"PATH": "/usr/bin:/bin", "PORT": str(port)},
    )
    try:
        import urllib.request, urllib.error
        time.sleep(2)
        notes, ok = [], True
        for method, path, data in [
            ("GET", "/definitely-not-a-route", None),
            ("GET", "/notes/999999", None),
            ("POST", "/notes", b"not json"),
        ]:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}", data=data, method=method,
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=3) as r:
                    notes.append(f"{method} {path} -> {r.status}")
                    if r.status >= 500:
                        ok = False
            except urllib.error.HTTPError as e:
                notes.append(f"{method} {path} -> {e.code}")
                if e.code >= 500:
                    ok = False
            except Exception as exc:
                notes.append(f"{method} {path} -> error {exc}")
        log_evidence(stage, "adversarial", ok, "; ".join(notes))
        return ok, "; ".join(notes)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def contract_endpoints(job_text: str) -> list[tuple[str, str]]:
    """Extract METHOD /path pairs the job explicitly requires."""
    found = re.findall(r"\b(GET|POST|PUT|PATCH|DELETE)\s+(/[\w/{}.-]+)", job_text)
    seen, out = set(), []
    for method, path in found:
        path = re.sub(r"\{[^}]+\}", "1", path)
        if (method, path) not in seen:
            seen.add((method, path))
            out.append((method, path))
    return out


def contract_probe(job_text: str, port: int = 8767,
                   stage: str = "") -> tuple[bool, str]:
    """Probe every endpoint the job names; none may 404/501/500
    (except explicit missing-resource probes)."""
    endpoints = contract_endpoints(job_text)
    app = WORKSPACE / "app.py"
    if not endpoints or not app.exists():
        return True, "no contract endpoints to probe"
    proc = subprocess.Popen(
        [sys.executable, "app.py"], cwd=WORKSPACE,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env={"PATH": "/usr/bin:/bin", "PORT": str(port)},
    )
    try:
        import urllib.request, urllib.error
        time.sleep(2)
        notes, ok = [], True
        for method, path in endpoints:
            data = b'{"title":"probe","body":"probe","name":"probe","url":"https://example.com"}' if method in ("POST", "PUT", "PATCH") else None
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}", data=data, method=method,
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=3) as r:
                    notes.append(f"{method} {path} -> {r.status}")
            except urllib.error.HTTPError as e:
                notes.append(f"{method} {path} -> {e.code}")
                if e.code in (404, 501) or e.code >= 500:
                    # /notes/1 may legitimately 404 before creation order;
                    # only fail hard on 501/500 or collection 404.
                    if e.code != 404 or not re.search(r"/\d+$", path):
                        ok = False
            except Exception as exc:
                notes.append(f"{method} {path} -> error {exc}")
                ok = False
        log_evidence(stage, "contract", ok, "; ".join(notes))
        return ok, "; ".join(notes)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def fuzz_probe(job_text: str, port: int = 8768,
               stage: str = "") -> tuple[bool, str]:
    """Hidden-test inference + fuzzing: edge payloads judges love.
    Any 500 is a failure; 4xx is correct handling."""
    endpoints = contract_endpoints(job_text)
    app = WORKSPACE / "app.py"
    if not endpoints or not app.exists():
        return True, "no endpoints to fuzz"
    proc = subprocess.Popen(
        [sys.executable, "app.py"], cwd=WORKSPACE,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env={"PATH": "/usr/bin:/bin", "PORT": str(port)},
    )
    try:
        import urllib.request, urllib.error
        time.sleep(2)
        payloads = [b"", b"{}", b"[]", b'{"title": 123}', b'{"title": null}',
                    b'{"title": "' + b"x" * 5000 + b'"}', b"not json",
                    b'{"unexpected": "field"}']
        notes, ok, checked = [], True, 0
        for method, path in endpoints:
            if method not in ("POST", "PUT", "PATCH"):
                continue
            for payload in payloads:
                checked += 1
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}", data=payload,
                    method=method, headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=3) as r:
                        if r.status >= 500:
                            ok = False
                            notes.append(f"{method} {path} payload={payload[:30]!r} -> {r.status}")
                except urllib.error.HTTPError as e:
                    if e.code >= 500:
                        ok = False
                        notes.append(f"{method} {path} payload={payload[:30]!r} -> {e.code}")
                except Exception as exc:
                    ok = False
                    notes.append(f"{method} {path} -> error {exc}")
        # Inference: collection GET must return JSON list, health JSON object.
        for method, path in endpoints:
            if method != "GET":
                continue
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}{path}", timeout=3) as r:
                    body = r.read()
                    json.loads(body or b"null")
            except urllib.error.HTTPError:
                pass
            except Exception as exc:
                ok = False
                notes.append(f"GET {path} non-JSON/error: {exc}")
        detail = f"{checked} fuzz payloads, " + ("; ".join(notes) if notes else "no 500s")
        log_evidence(stage, "fuzz", ok, detail)
        return ok, detail
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
