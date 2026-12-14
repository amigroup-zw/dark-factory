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


def test_contract_extraction_and_gaps():
    from contract import checklist, coverage_gaps, endpoints, error_codes
    job = ("POST /widgets {name} -> 201. GET /widgets/{id}. "
           "Unknown widget is 404 `widget_missing`. Bad body is 422 `validation_failed`.")
    assert ("POST", "/widgets") in endpoints(job)
    assert "widget_missing" in error_codes(job)
    assert "validation_failed" in error_codes(job)
    assert "checklist" in checklist(job).lower()
    gaps = coverage_gaps(job, "POST /widgets tested, validation_failed seen")
    assert any("widget_missing" in g for g in gaps)


def test_scaffold_is_threaded_and_durable():
    scaffold = (ROOT / "scaffolds" / "app.py").read_text()
    assert "ThreadingHTTPServer" in scaffold
    assert "journal_mode=WAL" in scaffold
    assert "synchronous=FULL" in scaffold
    assert "retry_keys" in scaffold


def test_generated_service_is_threaded():
    from codegen import generate_app
    app = generate_app('POST /notes {"title": "x"} GET /notes')
    assert "ThreadingHTTPServer" in app
    assert "journal_mode=WAL" in app
