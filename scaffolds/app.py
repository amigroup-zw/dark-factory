"""Generic stdlib-only HTTP service scaffold.

Zero dependencies: builds and runs offline in a clean container.
Domain logic goes in handle() routes; storage is sqlite3.

Baked in because stateful specs keep asking: threaded server (concurrent
requests in parallel), WAL + synchronous=FULL + busy_timeout (a sent
response stays true after a hard kill; writers wait, not error), strict
JSON bodies with unknown-field rejection, a retry-key store for replaying
repeated requests, and one error envelope for every refusal.
"""

import hashlib
import json
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

DB_PATH = os.environ.get("DB_PATH", "app.db")
_WRITE_LOCK = threading.Lock()


def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db():
    with db() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS items "
            "(id INTEGER PRIMARY KEY, name TEXT, data TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS retry_keys "
            "(caller TEXT, key TEXT, fingerprint TEXT, status INTEGER, "
            "body TEXT, PRIMARY KEY (caller, key))"
        )


def fingerprint(method, path, body_bytes):
    return hashlib.sha256(
        method.encode() + b"\n" + path.encode() + b"\n" + body_bytes
    ).hexdigest()


def replay_or_none(caller, key, fp):
    """(status, payload) to replay, ('conflict', None) on key reuse with a
    different request, or None when this key is new."""
    with db() as conn:
        row = conn.execute(
            "SELECT fingerprint, status, body FROM retry_keys "
            "WHERE caller=? AND key=?", (caller, key)).fetchone()
    if row is None:
        return None
    if row["fingerprint"] != fp:
        return ("conflict", None)
    return (row["status"], json.loads(row["body"]))


def record_response(caller, key, fp, status, payload):
    with _WRITE_LOCK, db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO retry_keys VALUES (?,?,?,?,?)",
            (caller, key, fp, status, json.dumps(payload)))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status, payload):
        body = json.dumps(payload).encode() if status != 204 else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)
        return status, payload

    def _error(self, status, code, message):
        return self._send(status, {"error": {"code": code, "message": message}})

    def _body(self):
        """(dict, raw) or (None, raw) when the body is not a JSON object."""
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            parsed = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return None, raw
        return (parsed if isinstance(parsed, dict) else None), raw

    @staticmethod
    def _unknown_fields(data, allowed):
        return sorted(set(data) - set(allowed))

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            return self._send(200, {"status": "ok"})
        if path == "/items":
            with db() as conn:
                rows = conn.execute("SELECT * FROM items ORDER BY id").fetchall()
            return self._send(200, [dict(r) for r in rows])
        return self._error(404, "not_found", "not found")

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/items":
            data, _ = self._body()
            if data is None or self._unknown_fields(data, {"name", "data"}):
                return self._error(422, "validation_failed", "invalid body")
            with _WRITE_LOCK, db() as conn:
                cur = conn.execute(
                    "INSERT INTO items (name, data) VALUES (?, ?)",
                    (data.get("name", ""), json.dumps(data)),
                )
                item_id = cur.lastrowid
            return self._send(201, {"id": item_id, **data})
        return self._error(404, "not_found", "not found")

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128  # default backlog of 5 stalls bursts of clients


if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", "8000"))
    Server(("0.0.0.0", port), Handler).serve_forever()
