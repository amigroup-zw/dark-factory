"""Generate the submission evidence bundle from factory logs.

Judges read a story with numbers: stages, evidence, cost.
"""

from __future__ import annotations

import json
import pathlib

ROOT = pathlib.Path(__file__).parent


def bundle() -> str:
    lines = ["# Dark Factory — Evidence Bundle", ""]
    contract = ROOT / "contract.txt"
    if contract.exists():
        lines += ["## Job", "", contract.read_text()[:2000], ""]
    evidence = ROOT / "evidence.jsonl"
    if evidence.exists():
        lines += ["## Harness evidence", ""]
        for raw in evidence.read_text().splitlines():
            try:
                e = json.loads(raw)
            except json.JSONDecodeError:
                continue
            mark = "PASS" if e.get("ok") else "FAIL"
            lines.append(f"- [{mark}] {e.get('stage')} / {e.get('kind')}: "
                         f"{str(e.get('detail', ''))[:200]}")
        lines.append("")
    ledger = ROOT / "cost_ledger.jsonl"
    if ledger.exists():
        total, tokens_in, tokens_out, calls = 0.0, 0, 0, 0
        for raw in ledger.read_text().splitlines():
            try:
                e = json.loads(raw)
            except json.JSONDecodeError:
                continue
            total += float(e.get("cost_usd", 0))
            tokens_in += int(e.get("input_tokens", 0))
            tokens_out += int(e.get("output_tokens", 0))
            calls += 1
        lines += ["## Cost (small-model proof)", "",
                  f"- Model calls: {calls}",
                  f"- Tokens: {tokens_in} in / {tokens_out} out",
                  f"- Total cost: ${total:.4f}", ""]
    workspace = ROOT / "workspace"
    if workspace.exists():
        files = sorted(str(p.relative_to(workspace))
                       for p in workspace.rglob("*") if p.is_file()
                       and "__pycache__" not in str(p))
        lines += ["## Delivered files", ""] + [f"- {f}" for f in files] + [""]
    return "\n".join(lines)


if __name__ == "__main__":
    out = ROOT / "EVIDENCE.md"
    out.write_text(bundle(), encoding="utf-8")
    print(f"wrote {out}")
