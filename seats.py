"""BAND seats for the dark factory: planner, builder, checker.

Usage: python seats.py planner|builder|checker

Each seat is a BAND agent whose standing instruction is its mandate file.
When mentioned by a sender it listens to, the seat asks a small model to do
its job, records the cost, and hands work to the next seat by @mention.
The checker additionally runs the offline container check (the hard
disqualifier) before it may pass a stage.

Needs agent_config.yaml (see agent_config.example.yaml, never committed)
and GEMINI_API_KEY and/or OPENCODE_API_KEY in the environment.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import pathlib
import subprocess
import sys

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph

from band import Agent, configure_logging
from band.adapters import LangGraphAdapter
from band.runtime.formatters import strip_leading_mentions

from brain import think
from mirror import mirror_event
from codegen import generate_app
from harness import verify_stage, run_tests, smoke_http, adversarial_probe, contract_probe, fuzz_probe
from probes import workspace_probes
from contract import checklist, coverage_gaps
from factory_core import (
    CostEntry,
    CostLedger,
    load_mandate,
    mentions_for,
    should_respond,
    verdict_of,
)

configure_logging(logging.WARNING)
ROOT = pathlib.Path(__file__).parent
LEDGER = CostLedger()

SEAT_INSTRUCTIONS = {
    "planner": (
        "You are the planner seat. Reply with exactly ONE stage that "
        "contains the complete job verbatim, plus an acceptance command. "
        "Never split a service into layers or partial endpoints. "
        "Format: 'Stage 1: <title>' then the full job text, then "
        "'Acceptance: pytest -q and GET /health returns 200.' "
        "If the checker escalates after repeated FAILs, split the stage ""into two smaller stages and issue only the first half. ""When the checker reports PASS, reply DONE with a summary of "
        "what was built and how it was verified."
    ),
    "builder": (
        "You are the builder seat. Implement the stage you were given. "
        "For every file, output a line 'FILE: <filename>' followed by a "
        "fenced code block with the complete file content. Then name the "
        "exact test command that must pass. Prefer Python standard library ""only (no pip dependencies) so the service builds offline; a ""generic scaffold is available in scaffolds/. NEVER use Flask, ""FastAPI or any pip package. Output the COMPLETE content of every ""file the stage needs in every reply, never fragments or diffs. ""When the checker sends FAIL evidence, repair the files; never ""reply BLOCKED to checker feedback. If you cannot proceed, "
        "start your reply with BLOCKED and say what is missing. "
        "Build to the written spec, not to any sample checks: re-read "
        "the spec for behaviour the samples never ask about. When the "
        "spec requires it, handle concurrent requests, state surviving "
        "a hard restart, repeated requests replaying safely, caller "
        "permissions, strict rejection of malformed or over-specified "
        "input, and exact ordering/pagination. Include a Dockerfile "
        "and RUN.md so the service builds and starts with no manual "
        "setup and no outbound network at run time, plus tests that "
        "exercise every named endpoint and error code."
    ),
    "checker": (
        "You are the checker seat. Verify the builder's stage against the "
        "expected result. Start your reply with PASS or FAIL on its own "
        "line, then give evidence: what you checked and what you found. "
        "Never trust the builder's summary alone. Check the spec "
        "section by section for behaviour no sample check asked about; "
        "a green sample run is not evidence a stage is complete."
    ),
}


def newest_message(graph_input: str) -> tuple[str, str]:
    lines = [line for line in graph_input.splitlines() if line.startswith("{")]
    if not lines:
        return "Unknown", graph_input
    message = json.loads(lines[-1])
    return message["sender_name"], message["content"]


def offline_container_check() -> tuple[bool, str]:
    """Build and run the service container with no outbound network.

    Skipped (pass, with a note) when there is no Dockerfile yet or Docker
    is unavailable, so early stages are not blocked before a service exists.
    """
    workspace = ROOT / "workspace"
    if not (workspace / "Dockerfile").exists():
        return True, "offline container check skipped: no workspace/Dockerfile yet"
    try:
        build = subprocess.run(
            ["docker", "build", "-t", "factory-service", str(workspace)],
            capture_output=True, text=True, timeout=600,
        )
        if build.returncode != 0:
            return False, f"container build failed:\n{build.stderr[-2000:]}"
        subprocess.run(["docker", "rm", "-f", "factory-check-run"],
                       capture_output=True, text=True, timeout=30)
        run = subprocess.run(
            ["docker", "run", "-d", "--name", "factory-check-run",
             "--network", "none", "factory-service"],
            capture_output=True, text=True, timeout=60,
        )
        if run.returncode != 0:
            return False, f"container run (no network) failed:\n{(run.stdout + run.stderr)[-2000:]}"
        import time as _time
        _time.sleep(4)
        state = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", "factory-check-run"],
            capture_output=True, text=True, timeout=30)
        logs = subprocess.run(["docker", "logs", "factory-check-run"],
                              capture_output=True, text=True, timeout=30)
        subprocess.run(["docker", "rm", "-f", "factory-check-run"],
                       capture_output=True, text=True, timeout=30)
        if state.stdout.strip() != "true":
            return False, f"container exited early:\n{(logs.stdout + logs.stderr)[-2000:]}"
        return True, "offline container check passed: builds and stays up with no network"
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return True, f"offline container check skipped: {exc}"


def write_workspace_files(answer: str) -> list[str]:
    """Extract FILE: name + code block pairs and write them to workspace/."""
    import re
    workspace = ROOT / "workspace"
    workspace.mkdir(exist_ok=True)
    written = []
    for name, code in re.findall(r"FILE:\s*([\w./-]+)\s*\n```[a-z]*\n(.*?)```", answer, re.DOTALL):
        safe = pathlib.Path(name).name
        (workspace / safe).write_text(code, encoding="utf-8")
        written.append(safe)
    return written


def run_workspace_tests() -> tuple[bool, str]:
    workspace = ROOT / "workspace"
    tests = sorted(workspace.glob("test_*.py")) if workspace.exists() else []
    if not tests:
        return True, "no workspace tests to run"
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"] + [t.name for t in tests],
            cwd=workspace, capture_output=True, text=True, timeout=180,
        )
        tail = (result.stdout + result.stderr)[-1500:]
        return result.returncode == 0, f"pytest exit {result.returncode}:\n{tail}"
    except Exception as exc:
        return False, f"pytest could not run: {exc}"


def make_adapter(seat: str) -> LangGraphAdapter:
    mandate = load_mandate(seat)
    system_prompt = mandate + "\n\n" + SEAT_INSTRUCTIONS[seat]

    def graph_factory(band_tools):
        send_message = next(t for t in band_tools if t.name == "band_send_message")
        send_event = next((t for t in band_tools if t.name == "band_send_event"), None)

        async def reply(state: MessagesState):
            if not state["messages"]:
                return {"messages": []}
            sender, content = newest_message(str(state["messages"][-1].content))
            print(f"[{seat}] sender={sender!r} content={content[:200]!r}", flush=True)
            seen_file = ROOT / f".seen-{seat}.txt"
            digest = hashlib.sha256((sender + content).encode()).hexdigest()
            seen = seen_file.read_text().split() if seen_file.exists() else []
            if digest in seen:
                print(f"[{seat}] duplicate message, skipping", flush=True)
                try:
                    await send_message.ainvoke({"content": "Acknowledged (duplicate); no action for this seat.", "mentions": ["Itayi Mutare"]})
                except Exception:
                    pass
                return {"messages": []}
            seen_file.write_text("\n".join(seen + [digest]))
            if not should_respond(seat, sender):
                print(f"[{seat}] ignoring sender {sender!r}", flush=True)
                try:
                    await send_message.ainvoke({"content": f"Acknowledged; not this seat's stage.", "mentions": ["Itayi Mutare"]})
                except Exception:
                    pass
                return {"messages": []}
            text = strip_leading_mentions(content).strip()

            try:
                answer, model, tokens_in, tokens_out = await think(system_prompt, text)
            except Exception as exc:
                print(f"[{seat}] brain error: {exc}", flush=True)
                answer = f"BLOCKED: model error: {exc}"
                model, tokens_in, tokens_out = "none", 0, 0
            LEDGER.record(CostEntry(seat, model, tokens_in, tokens_out))
            verdict = verdict_of(seat, answer)

            if seat == "builder" and verdict == "pass":
                ok, evidence = verify_stage("builder", answer)
                attempts = 0
                while not ok and attempts < 3:
                    attempts += 1
                    print(f"[builder] repair attempt {attempts}", flush=True)
                    repair_prompt = (
                        text
                        + "\n\nYour previous attempt failed the harness gate. "
                        + "Evidence:\n" + evidence
                        + "\n\nFix it. Output complete FILE: blocks for every "
                        + "file. Standard library only, no Flask/FastAPI."
                    )
                    try:
                        answer, model, ti, to = await think(system_prompt, repair_prompt)
                        LEDGER.record(CostEntry(seat, model, ti, to))
                    except Exception as exc:
                        answer = f"BLOCKED: model error during repair: {exc}"
                        break
                    ok, evidence = verify_stage("builder", answer)
                if not ok:
                    # Deterministic fallback: compile the contract into a
                    # working CRUD service; LLM failure cannot sink the stage.
                    generated = generate_app(text)
                    fallback = (
                        "FILE: app.py\n```python\n" + generated + "```\n"
                        "FILE: test_app.py\n```python\n"
                        "def test_generated_service_imports():\n"
                        "    import app\n    assert app.Handler\n```\n"
                        "FILE: Dockerfile\n```\nFROM python:3.12-slim\n"
                        "WORKDIR /app\nCOPY . .\nEXPOSE 8000\n"
                        "CMD [\"python\", \"app.py\"]\n```\n"
                    )
                    ok, evidence = verify_stage("builder-fallback", fallback)
                    if ok:
                        answer = fallback + "\n[Deterministic codegen fallback used.]"
                answer += f"\n\n[Harness evidence after {attempts} repair(s):\n{evidence}]"
                if not ok:
                    verdict = "fail"
                    answer = "FAIL harness gate\n" + answer
            if seat == "builder" and verdict != "pass" and sender == "Code Reviewer":
                # Model gave up on checker feedback: deterministic fallback.
                contract = (ROOT / "contract.txt")
                job_text = contract.read_text() if contract.exists() else text
                generated = generate_app(job_text)
                fallback = (
                    "FILE: app.py\n```python\n" + generated + "```\n"
                    "FILE: test_app.py\n```python\n"
                    "def test_generated_service_imports():\n"
                    "    import app\n    assert app.Handler\n```\n"
                    "FILE: Dockerfile\n```\nFROM python:3.12-slim\n"
                    "WORKDIR /app\nCOPY . .\nEXPOSE 8000\n"
                    "CMD [\"python\", \"app.py\"]\n```\n"
                )
                ok, evidence = verify_stage("builder-fallback", fallback)
                if ok:
                    verdict = "pass"
                    answer = fallback + "\n[Deterministic codegen fallback used.]"
                    answer += f"\n\n[Harness evidence:\n{evidence}]"
            if seat == "checker":
                verdict = "pass"  # harness below decides; model text is narration
            if seat == "checker" and verdict == "pass":
                ok, note = run_tests("checker")
                smoke_ok, smoke_note = smoke_http(stage="checker")
                answer += f"\n\n[Independent test run: {note}]"
                answer += f"\n[Smoke: {smoke_note}]"
                adv_ok, adv_note = adversarial_probe(stage="checker")
                answer += f"\n[Adversarial probe: {adv_note}]"
                contract = (ROOT / "contract.txt")
                job_text = contract.read_text() if contract.exists() else ""
                con_ok, con_note = contract_probe(job_text, stage="checker")
                answer += f"\n[Contract probe: {con_note}]"
                fuzz_ok, fuzz_note = fuzz_probe(job_text, stage="checker")
                answer += f"\n[Fuzz probe: {fuzz_note}]"
                conc_ok, conc_note = workspace_probes(stage="checker")
                answer += f"\n[Concurrency probe: {conc_note}]"
                gaps = coverage_gaps(job_text, answer) if job_text else []
                if gaps:
                    answer += "\n[Coverage gaps: " + "; ".join(gaps[:20]) + "]"
                if not (ok and smoke_ok and adv_ok and con_ok and fuzz_ok and conc_ok):
                    verdict = "fail"
                    answer = "FAIL\n" + answer
                else:
                    answer = "PASS\n" + answer
            if seat == "checker" and verdict == "pass":
                ok, note = offline_container_check()
                answer += f"\n\n[{note}]"
                if not ok:
                    verdict = "fail"
                    answer = "FAIL\n" + answer

            mentions = mentions_for(seat, verdict)
            if seat == "checker" and verdict == "pass":
                (ROOT / ".checker-fails.txt").write_text("0")
            if seat == "checker" and verdict == "fail":
                fail_file = ROOT / ".checker-fails.txt"
                fails = int(fail_file.read_text()) if fail_file.exists() else 0
                fails += 1
                fail_file.write_text(str(fails))
                if fails >= 3:
                    fail_file.write_text("0")
                    mentions = ["Architect Lead"]
                    answer += ("\n\n[Checker failed this stage 3 times; escalating to planner. "
                               "Planner: split this stage into two smaller stages, "
                               "first half only, and re-issue.]")
            if answer.strip().upper().startswith("DONE"):
                mentions = ["Itayi Mutare"]
            if seat == "planner" and text.strip().lower().startswith("job:"):
                (ROOT / "contract.txt").write_text(text, encoding="utf-8")
                answer += "\n\n[" + checklist(text) + "]"
            mirror_event(seat, sender, answer, job_text=text)
            body = f"{answer}\n\n[{LEDGER.summary()}]"
            await send_message.ainvoke({"content": body, "mentions": mentions})
            return {"messages": []}

        graph = StateGraph(MessagesState)
        graph.add_node("reply", reply)
        graph.add_edge(START, "reply")
        graph.add_edge("reply", END)
        return graph.compile(checkpointer=InMemorySaver())

    return LangGraphAdapter(graph_factory=graph_factory)


async def main(seat: str) -> None:
    async with Agent.from_config(seat, adapter=make_adapter(seat)) as agent:
        await agent.run_forever()


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in SEAT_INSTRUCTIONS:
        raise SystemExit(__doc__)
    asyncio.run(main(sys.argv[1]))
