import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))

from check_mandate import check
from factory_core import (
    CostEntry,
    CostLedger,
    load_mandate,
    mentions_for,
    should_respond,
    verdict_of,
)

ROOT = pathlib.Path(__file__).parent.parent


def test_mandates_are_clean_and_generic():
    for seat in ("planner", "builder", "checker"):
        assert check(ROOT / "mandates" / f"{seat}.md") == []
        assert "## Says no when" in load_mandate(seat)


def test_routing():
    assert should_respond("planner", "Driver")
    assert should_respond("builder", "Architect Lead")
    assert should_respond("checker", "Code Author")
    assert not should_respond("builder", "Driver")
    assert mentions_for("builder", "pass") == ["Code Reviewer"]
    assert mentions_for("checker", "fail") == ["Code Author"]


def test_verdicts():
    assert verdict_of("checker", "PASS\nevidence") == "pass"
    assert verdict_of("checker", "looks fine") == "fail"
    assert verdict_of("builder", "BLOCKED: no key") == "fail"
    assert verdict_of("builder", "done, files below") == "pass"


def test_cost_ledger(tmp_path):
    ledger = CostLedger(tmp_path / "ledger.jsonl")
    ledger.record(CostEntry("planner", "gemini-3.5-flash-lite", 100_000, 10_000))
    summary = ledger.summary()
    assert "$0.0140" in summary
    assert (tmp_path / "ledger.jsonl").exists()
