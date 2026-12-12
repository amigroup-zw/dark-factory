"""Check mandate files for task-specific detail.

A mandate must stay generic: no endpoint paths, HTTP status codes,
field names in code, or superlatives. Task detail belongs in the job
message. Run in CI before every push.

Usage: python3 check_mandate.py mandates/planner.md [...]
Exit code 0 = clean, 1 = findings.
"""

from __future__ import annotations

import pathlib
import re
import sys

REQUIRED_SECTIONS = ("## Owns", "## Picks up work", "## Passes work on", "## Says no when")

PATTERNS = {
    "endpoint path": re.compile(r"/v\d+/[\w{}/-]+"),
    "HTTP status code": re.compile(r"\bHTTP\s+[45]\d\d\b|\b[45]\d\d\s+error\b", re.IGNORECASE),
    "field name": re.compile(r"`[a-z]+_[a-z_]+`"),
    "superlative": re.compile(
        r"\b(best|fastest|slowest|biggest|smallest|cheapest|most|least|always|never|every|all)\b",
        re.IGNORECASE,
    ),
}


def check(path: pathlib.Path) -> list[str]:
    findings: list[str] = []
    text = path.read_text(encoding="utf-8")
    for section in REQUIRED_SECTIONS:
        if section not in text:
            findings.append(f"{path}: missing section {section!r}")
    for lineno, line in enumerate(text.splitlines(), start=1):
        for kind, pattern in PATTERNS.items():
            for match in pattern.finditer(line):
                # 'all'/'every' inside ordinary prose is fine; only flag
                # superlatives that compare against everything else.
                if kind == "superlative" and match.group(0).lower() in {"all", "every", "most"}:
                    continue
                findings.append(f"{path}:{lineno}: {kind}: {match.group(0)!r}")
    return findings


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    all_findings: list[str] = []
    for name in argv:
        all_findings.extend(check(pathlib.Path(name)))
    for finding in all_findings:
        print(finding)
    print(f"checked {len(argv)} files, {len(all_findings)} findings")
    return 1 if all_findings else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
