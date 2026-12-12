"""Core logic for the dark factory seats.

Pure, testable pieces: mandate loading, handoff routing, cost ledger.
The BAND wiring lives in seats.py; the model call lives in brain.py.
"""

from __future__ import annotations

import json
import pathlib
import time
from dataclasses import dataclass

ROOT = pathlib.Path(__file__).parent

SEATS = ("planner", "builder", "checker")

# Who each seat hands work to when it succeeds / fails.
HANDOFF = {
    "planner": {"pass": ["Code Author"], "fail": []},
    "builder": {"pass": ["Code Reviewer"], "fail": ["Architect Lead"]},
    "checker": {"pass": ["Architect Lead"], "fail": ["Code Author"]},
}

# Senders each seat listens to. Anyone else mentioning the seat is ignored,
# which keeps the room routing deterministic.
LISTENS_TO = {
    "planner": {"Driver", "Code Reviewer", "Architect Author"},
    "builder": {"Architect Lead", "Code Reviewer"},
    "checker": {"Code Author"},
}


def load_mandate(seat: str) -> str:
    if seat not in SEATS:
        raise ValueError(f"unknown seat {seat!r}, expected one of {SEATS}")
    return (ROOT / "mandates" / f"{seat}.md").read_text(encoding="utf-8")


KNOWN_AGENTS = {"Architect Lead", "Architect Author", "Architect Reviewer",
                "Code Author", "Code Reviewer"}

def should_respond(seat: str, sender: str) -> bool:
    if sender in LISTENS_TO[seat]:
        return True
    # The planner also takes jobs posted directly by a person.
    return seat == "planner" and sender not in KNOWN_AGENTS


def mentions_for(seat: str, verdict: str) -> list[str]:
    return HANDOFF[seat].get(verdict, [])


def verdict_of(seat: str, model_text: str) -> str:
    """Checker replies must start with PASS or FAIL; other seats pass work on
    unless they explicitly report BLOCKED."""
    head = model_text.strip().splitlines()[0].strip().upper() if model_text.strip() else ""
    if seat == "checker":
        return "pass" if head.startswith("PASS") else "fail"
    return "fail" if head.startswith("BLOCKED") else "pass"


@dataclass
class CostEntry:
    seat: str
    model: str
    input_tokens: int
    output_tokens: int
    ts: float = 0.0

    def __post_init__(self) -> None:
        if not self.ts:
            self.ts = time.time()


# Rough public list prices, USD per 1M tokens, for the ledger only.
# The point is proving the run was cheap, not billing accuracy.
PRICES = {
    "gemini-3.5-flash-lite": (0.10, 0.40),
    "gemini-flash-latest": (0.30, 2.50),
    "deepseek-v4.1-flash-free": (0.0, 0.0),
    "big-pickle": (0.0, 0.0),
}


def cost_usd(entry: CostEntry) -> float:
    price_in, price_out = PRICES.get(entry.model, (0.0, 0.0))
    return entry.input_tokens / 1e6 * price_in + entry.output_tokens / 1e6 * price_out


class CostLedger:
    def __init__(self, path: pathlib.Path | None = None) -> None:
        self.path = path or (ROOT / "cost_ledger.jsonl")
        self.entries: list[CostEntry] = []

    def record(self, entry: CostEntry) -> float:
        self.entries.append(entry)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({**entry.__dict__, "cost_usd": cost_usd(entry)}) + "\n")
        return cost_usd(entry)

    def summary(self) -> str:
        total = sum(cost_usd(e) for e in self.entries)
        tokens = sum(e.input_tokens + e.output_tokens for e in self.entries)
        by_seat: dict[str, float] = {}
        for e in self.entries:
            by_seat[e.seat] = by_seat.get(e.seat, 0.0) + cost_usd(e)
        parts = ", ".join(f"{seat} ${amount:.4f}" for seat, amount in sorted(by_seat.items()))
        return f"Cost so far: ${total:.4f} ({tokens} tokens; {parts})"
