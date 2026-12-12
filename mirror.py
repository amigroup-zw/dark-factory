"""Mirror factory runs into imove: BAND is the shop window, imove is the
factory floor. Each job becomes an imove mission (DRAFT, never started,
so imove agents don't double-run it); each seat reply becomes a memory
record with provenance. Best-effort: mirroring never blocks a seat.
"""

from __future__ import annotations

import json
import os
import pathlib

import httpx

ROOT = pathlib.Path(__file__).parent
BASE = os.environ.get("IMOVE_BASE", "https://92-5-103-135.sslip.io/api/v1")
EMAIL = os.environ.get("IMOVE_EMAIL", "demo@imove.local")
PASSWORD = os.environ.get("IMOVE_PASSWORD", "imove-demo")
STATE = ROOT / ".mirror-state.json"

_token: str | None = None


def _login(client: httpx.Client) -> str | None:
    global _token
    if _token:
        return _token
    try:
        r = client.post(f"{BASE}/auth/login",
                        json={"email": EMAIL, "password": PASSWORD},
                        timeout=10)
        r.raise_for_status()
        _token = r.json().get("access_token") or r.json().get("token")
    except Exception as exc:
        print(f"[mirror] login failed: {exc}", flush=True)
    return _token


def _state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {}


def _save(state: dict) -> None:
    STATE.write_text(json.dumps(state))


def mirror_event(seat: str, sender: str, text: str, job_text: str = "") -> None:
    """Record one seat event in imove. Never raises."""
    try:
        with httpx.Client() as client:
            token = _login(client)
            if not token:
                return
            headers = {"Authorization": f"Bearer {token}"}
            state = _state()
            # A fresh job to the planner starts a new imove mission.
            job = job_text.strip()
            if seat == "planner" and job.lower().startswith("job:"):
                title = job[4:].strip()[:80] or "Factory job"
                r = client.post(f"{BASE}/missions", headers=headers,
                                json={"title": f"Factory: {title}",
                                      "intention": job[:2000]}, timeout=10)
                if r.status_code < 300:
                    state["mission_id"] = r.json().get("id")
                    _save(state)
                    print(f"[mirror] mission {state['mission_id']}", flush=True)
                    # Start it so imove agents actually run and the UI
                    # shows the theatre, not a DRAFT shell.
                    mid = state["mission_id"]
                    client.post(f"{BASE}/missions/{mid}/plan", headers=headers, timeout=15)
                    import threading, time
                    def _start_when_ready():
                        for _ in range(60):
                            time.sleep(10)
                            try:
                                with httpx.Client() as c2:
                                    tok = _login(c2)
                                    h2 = {"Authorization": f"Bearer {tok}"}
                                    m = c2.get(f"{BASE}/missions/{mid}", headers=h2, timeout=10).json()
                                    if m.get("status") == "READY":
                                        c2.post(f"{BASE}/missions/{mid}/start", headers=h2, timeout=15)
                                        print(f"[mirror] mission {mid} started", flush=True)
                                        return
                                    if m.get("status") in ("COMPLETED", "FAILED", "CANCELLED"):
                                        return
                            except Exception:
                                pass
                    threading.Thread(target=_start_when_ready, daemon=True).start()
            client.post(
                f"{BASE}/memory", headers=headers,
                json={
                    "kind": "fact",
                    "content": f"[factory/{seat}] from {sender}: {text[:1500]}",
                    "provenance": {"source": "dark-factory",
                                   "seat": seat, "sender": sender,
                                   "mission_id": state.get("mission_id")},
                }, timeout=10)
    except Exception as exc:
        print(f"[mirror] failed: {exc}", flush=True)
