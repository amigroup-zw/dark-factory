"""Generic contract extraction from a job/spec text.

Turns a prose specification into a checklist the seats can work against:
every named endpoint, error code, status code and section heading. The
checker uses it to report coverage gaps (named in the spec, never probed
or tested) instead of trusting a summary. Nothing here knows what the
job is about; it only reads the shape of the text it is given.
"""

from __future__ import annotations

import re


def endpoints(job_text: str) -> list[tuple[str, str]]:
    """METHOD /path pairs the text explicitly names, in first-seen order."""
    found = re.findall(r"\b(GET|POST|PUT|PATCH|DELETE)\s+(/[\w/{}.-]+)", job_text)
    seen, out = set(), []
    for method, path in found:
        path = path.rstrip(".,;:")
        if (method, path) not in seen:
            seen.add((method, path))
            out.append((method, path))
    return out


def error_codes(job_text: str) -> list[str]:
    """Backticked snake_case codes named near an HTTP status, e.g. `409 x_y`."""
    codes = re.findall(r"\b[45]\d\d\s+`([a-z][a-z0-9_]*)`", job_text)
    codes += re.findall(r"`([a-z][a-z0-9_]*)`\s*(?:error|refusal)", job_text)
    seen, out = set(), []
    for code in codes:
        if code not in seen:
            seen.add(code)
            out.append(code)
    return out


def status_codes(job_text: str) -> list[int]:
    return sorted({int(s) for s in re.findall(r"\b([1-5]\d\d)\b", job_text)})


def sections(job_text: str) -> list[str]:
    return [h.strip() for h in re.findall(r"^#{1,3}\s+(.+)$", job_text, re.MULTILINE)]


def checklist(job_text: str) -> str:
    """A compact coverage checklist for planner/builder/checker handoffs."""
    lines = ["Contract checklist extracted from the job text:"]
    eps = endpoints(job_text)
    lines.append(f"- endpoints ({len(eps)}): " +
                 ", ".join(f"{m} {p}" for m, p in eps) or "- endpoints: none named")
    codes = error_codes(job_text)
    if codes:
        lines.append(f"- error codes ({len(codes)}): " + ", ".join(codes))
    statuses = status_codes(job_text)
    if statuses:
        lines.append("- status codes named: " + ", ".join(map(str, statuses)))
    heads = sections(job_text)
    if heads:
        lines.append(f"- spec sections ({len(heads)}): " + "; ".join(heads[:40]))
    lines.append("- every endpoint and error code above needs a test or a probe; "
                 "a named behaviour with no check is unfinished work")
    return "\n".join(lines)


def coverage_gaps(job_text: str, evidence_text: str) -> list[str]:
    """Endpoints/error codes named in the job but absent from evidence.

    Evidence is whatever the builder/checker produced: test names, probe
    output, file contents. A gap is not proof of a bug, but it is proof
    nobody checked, which is what the checker exists to catch.
    """
    gaps = []
    for method, path in endpoints(job_text):
        stem = re.sub(r"\{[^}]+\}", "", path).rstrip("/")
        if stem and stem not in evidence_text and path not in evidence_text:
            gaps.append(f"endpoint never exercised: {method} {path}")
    for code in error_codes(job_text):
        if code not in evidence_text:
            gaps.append(f"error code never exercised: {code}")
    return gaps
