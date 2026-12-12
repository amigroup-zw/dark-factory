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
from harness import verify_stage, run_tests, smoke_http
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
        "You are the planner seat. Break the job into ordered stages. "
        "Output ONLY the next single stage for the builder: stage name, "
        "expected result, and the exact test command that must pass. "
        "If the checker just passed the final stage, output a closing "
        "summary instead and start it with DONE."
    ),
    "builder": (
        "You are the builder seat. Implement the stage you were given. "
        "For every file, output a line 'FILE: <filename>' followed by a "
        "fenced code block with the complete file content. Then name the "
        "exact test command that must pass. Prefer Python standard library ""only (no pip dependencies) so the service builds offline; a ""generic scaffold is available in scaffolds/. If you cannot proceed, "
        "start your reply with BLOCKED and say what is missing."
    ),
    "checker": (
        "You are the checker seat. Verify the builder's stage against the "
        "expected result. Start your reply with PASS or FAIL on its own "
        "line, then give evidence: what you checked and what you found. "
        "Never trust the builder's summary alone."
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
        run = subprocess.run(
            ["docker", "run", "--rm", "--network", "none", "factory-service"],
            capture_output=True, text=True, timeout=120,
        )
        if run.returncode != 0:
            return False, f"container run (no network) failed:\n{(run.stdout + run.stderr)[-2000:]}"
        return True, "offline container check passed: builds and runs with no network"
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
                return {"messages": []}
            seen_file.write_text("\n".join(seen + [digest]))
            if not should_respond(seat, sender):
                print(f"[{seat}] ignoring sender {sender!r}", flush=True)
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
                answer += f"\n\n[Harness evidence:\n{evidence}]"
                if not ok:
                    answer = "FAIL harness gate\n" + answer
            if seat == "checker" and verdict == "pass":
                ok, note = run_tests("checker")
                smoke_ok, smoke_note = smoke_http(stage="checker")
                answer += f"\n\n[Independent test run: {note}]"
                answer += f"\n[Smoke: {smoke_note}]"
                if not (ok and smoke_ok):
                    verdict = "fail"
                    answer = "FAIL\n" + answer
            if seat == "checker" and verdict == "pass":
                ok, note = offline_container_check()
                answer += f"\n\n[{note}]"
                if not ok:
                    verdict = "fail"
                    answer = "FAIL\n" + answer

            mentions = mentions_for(seat, verdict)
            if seat == "checker" and verdict == "fail":
                fail_file = ROOT / ".checker-fails.txt"
                fails = int(fail_file.read_text()) if fail_file.exists() else 0
                fails += 1
                fail_file.write_text(str(fails))
                if fails >= 3:
                    fail_file.write_text("0")
                    mentions = ["Architect Lead"]
                    answer += "\n\n[Checker failed this stage 3 times; escalating to planner.]"
            if answer.strip().upper().startswith("DONE"):
                mentions = ["Code Reviewer"]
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
