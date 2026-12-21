from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from typing import Any, Callable

from .core import ApiError, canonical_json, compute_token_index, empty_state, err

class Store:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        self.state: dict[str, Any] = empty_state()
        self._load_or_init()

    def _load_or_init(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._validate_loaded_state(data)
            self.state = data
            self.state["token_index"] = compute_token_index(self.state)
        else:
            self._persist(self.state)

    def _persist(self, state: dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="state-", suffix=".json", dir=os.path.dirname(self.path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(state, f, separators=(",", ":"), sort_keys=False, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            self._fsync_dir(os.path.dirname(self.path))
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def _fsync_dir(self, path: str) -> None:
        try:
            dfd = os.open(path, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(dfd)
        except OSError:
            # Windows may not support fsync on directories.
            pass
        finally:
            os.close(dfd)

    def _validate_loaded_state(self, data: Any) -> None:
        # Minimal structural validation for persisted own state.
        if not isinstance(data, dict):
            raise RuntimeError("corrupt state")
        for k in ["version", "highest_day", "teams", "deployments", "feed_token", "scanner_token", "ops_token", "tokens_ever", "idempotency"]:
            if k not in data:
                raise RuntimeError("corrupt state")

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return copy.deepcopy(self.state)

    def mutate(self, fn: Callable[[dict[str, Any]], Any]) -> Any:
        with self.lock:
            draft = copy.deepcopy(self.state)
            draft["token_index"] = compute_token_index(draft)
            result = fn(draft)
            # recompute index before persist to keep consistent
            draft["token_index"] = compute_token_index(draft)
            self._persist(draft)
            self.state = draft
            return result

    def read(self, fn: Callable[[dict[str, Any]], Any]) -> Any:
        with self.lock:
            snap = copy.deepcopy(self.state)
            snap["token_index"] = compute_token_index(snap)
            return fn(snap)

    def replace_state(self, new_state: dict[str, Any]) -> None:
        with self.lock:
            new_state["token_index"] = compute_token_index(new_state)
            self._persist(new_state)
            self.state = new_state

def make_store() -> Store:
    path = os.environ.get("DATA_PATH", "/data/state.json")
    return Store(path)
