"""Deterministic contract-to-service generator.

Outside-the-box core: most hackathon services are CRUD over named
resources. Instead of asking a small model to invent that from scratch,
compile the job contract into a working stdlib service deterministically.
The LLM then only fills domain logic the generator cannot infer.
"""

from __future__ import annotations

import re


def parse_resources(job: str) -> dict[str, list[str]]:
    """Resource name -> fields, inferred from POST /resource {fields}."""
    resources: dict[str, list[str]] = {}
    for path, body in re.findall(r"POST\s+/([\w-]+)[^{]*\{([^}]+)\}", job):
        if path in ("health",):
            continue
        fields = re.findall(r'"(\w+)"\s*:', body)
        fields = [f for f in fields if f != "id"]
        if fields:
            resources[path] = fields
    for path in re.findall(r"\b(?:GET|DELETE|PUT|PATCH)\s+/([\w-]+)", job):
        if path not in ("health", "search") and path not in resources:
            resources.setdefault(path, ["name"])
    return resources


def generate_app(job: str) -> str:
    resources = parse_resources(job)
    tables = "\n".join(
        f'        conn.execute("CREATE TABLE IF NOT EXISTS {name} '
        f'(id INTEGER PRIMARY KEY, '
        + ", ".join(f"{f} TEXT" for f in fields) + ')")'
        for name, fields in resources.items()
    ) or '        pass'
    routes = []
    for name, fields in resources.items():
        cols = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        vals = ", ".join(f'data.get("{f}", "")' for f in fields)
        required = " or ".join(f'not data.get("{f}")' for f in fields)
        routes.append(f'''
        if path == "/{name}" and method == "POST":
            data = self._body()
            if {required}:
                return self._send(400, {{"error": "{' and '.join(fields)} required"}})
            with db() as conn:
                cur = conn.execute("INSERT INTO {name} ({cols}) VALUES ({marks})", ({vals},))
                row = conn.execute("SELECT * FROM {name} WHERE id=?", (cur.lastrowid,)).fetchone()
            return self._send(201, dict(row))
        if path == "/{name}" and method == "GET":
            with db() as conn:
                rows = conn.execute("SELECT * FROM {name}").fetchall()
            return self._send(200, [dict(r) for r in rows])
        m = re.fullmatch(r"/{name}/(\\d+)", path)
        if m and method == "GET":
            with db() as conn:
                row = conn.execute("SELECT * FROM {name} WHERE id=?", (m.group(1),)).fetchone()
            return self._send(200, dict(row)) if row else self._send(404, {{"error": "not found"}})
        if m and method == "DELETE":
            with db() as conn:
                cur = conn.execute("DELETE FROM {name} WHERE id=?", (m.group(1),))
            return self._send(204, {{}}) if cur.rowcount else self._send(404, {{"error": "not found"}})''')
    routes_code = "\n".join(routes)
    return f'''"""Generated stdlib service. Zero dependencies, offline-safe."""
import json, os, re, sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

DB_PATH = os.environ.get("DB_PATH", "app.db")

def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn

def init_db():
    with db() as conn:
{tables}

class Handler(BaseHTTPRequestHandler):
    def _send(self, status, payload):
        body = json.dumps(payload).encode() if status != 204 else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{{}}"
        try:
            parsed = json.loads(raw or b"{{}}")
            return parsed if isinstance(parsed, dict) else {{}}
        except json.JSONDecodeError:
            return {{}}
    def _handle(self, method):
        parsed = urlparse(self.path)
        path, query = parsed.path, parse_qs(parsed.query)
        if path == "/health":
            return self._send(200, {{"status": "ok"}})
        if path == "/search":
            q = (query.get("q") or [""])[0].lower()
            results = []
            with db() as conn:
                for table in {list(resources)!r}:
                    for row in conn.execute(f"SELECT * FROM {{table}}").fetchall():
                        if q in json.dumps(dict(row)).lower():
                            results.append(dict(row))
            return self._send(200, results)
{routes_code}
        return self._send(404, {{"error": "not found"}})
    def do_GET(self): self._handle("GET")
    def do_POST(self): self._handle("POST")
    def do_DELETE(self): self._handle("DELETE")
    def do_PUT(self): self._handle("PUT")
    def do_PATCH(self): self._handle("PATCH")
    def log_message(self, *args): pass

if __name__ == "__main__":
    init_db()
    class Server(ThreadingHTTPServer):
        daemon_threads = True
        request_queue_size = 128
    Server(("0.0.0.0", int(os.environ.get("PORT", "8000"))), Handler).serve_forever()
'''
