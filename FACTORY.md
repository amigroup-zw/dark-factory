# Factory design

A dark factory for the Starfield Labs × BAND hackathon: three coding-agent
seats in one BAND room that plan, build and check each other's work with no
human steering during a run, entirely on small/free models.

## The problem with agent teams

Most multi-agent demos fail the same way: an LLM judge declares PASS because
the output *looks* finished. Nothing was run, nothing was probed, and the
first hidden test finds the crash. This factory is built around removing
opinion from every step where a program can decide instead.

**LLM proposes, harness disposes.**

## Seats

| Seat (BAND name) | Mandate | Role |
| --- | --- | --- |
| Architect Lead | `mandates/planner.md` | Contract-first plan: resources, fields, endpoints, "done" per stage |
| Code Author | `mandates/builder.md` | Implements one stage, hands over with evidence |
| Code Reviewer | `mandates/checker.md` | Independent verification; verdict computed by the harness |

Routing between seats is deterministic (@mention handoffs with stage state),
not model-chosen. Duplicate or out-of-stage turns get a short acknowledgement
instead of derailing the run, and replayed messages after a restart are
deduplicated.

## Deterministic equipment

- **Harness** — writes the builder's files to a workspace, runs pytest and a
  smoke check, and returns exact failure evidence. The builder gets up to
  three self-repair attempts, changing approach on later attempts.
- **Codegen floor** — if the model fails the harness plus repairs, a
  deterministic generator turns the contract (named resources/fields) into a
  stdlib-only CRUD service with validation, 404s, health and search
  endpoints. Zero model calls; the run still delivers.
- **Computed checker** — PASS requires all of: pytest green, smoke green,
  adversarial probe, contract probe of every named endpoint, fuzzing of every
  write endpoint with edge payloads (any 500 or crash fails), and the service
  building/running in a clean container with `--network none`.
- **Adaptive splitting** — repeated checker failure escalates to the planner
  with an instruction to halve the stage rather than retry the same shape.
- **Contract checklist** — the job text is parsed into named endpoints, error codes and sections; the planner attaches it to the handoff and the checker reports any named behaviour no test or probe exercised.
- **Generic probes** — black-box checks for properties stateful specs keep requiring: 50 concurrent requests inside a 1-second budget, state surviving a hard kill and restart, repeated requests replaying under a retry key (and key reuse with a different request conflicting), unknown callers refused, malformed or over-specified bodies rejected. A rehearsal on an invented service caught the default listen backlog stalling concurrent bursts; the scaffold and code generator now use a deep backlog, threaded serving, and WAL with full sync.
- **Evidence bundle** — every run emits `EVIDENCE.md`: the job, harness
  evidence, cost ledger, delivered files.
- **Cost ledger** — appended to every seat reply, so a finished run states
  what it cost and on which models.

## Models

Small by design, pooled for resilience: Gemini Flash-Lite primary, with Groq
(gpt-oss-120b), SambaNova, OpenRouter and OpenCode free models as fallbacks,
and the codegen floor beneath all of them. Provider rate limits route around
instead of stopping the run. Rehearsals of full planner → builder → checker →
DONE runs have completed in seconds for fractions of a cent, which makes
iterate-and-rerun inside the build week practical.

## Rehearsed, not hoped

The factory was rehearsed on invented tasks before kick-off (notes service,
bookmarks service, Fibonacci) — never on the actual task. Rehearsals caught
and fixed: invented frameworks, partial-layer planning, format-based checker
fails, BLOCKED replies, a hanging container check, and a fuzz crash on
non-dict JSON bodies (now rejected in both scaffold and generated code).

## Rules kept

- Mandates generic, linted by `check_mandate.py` (0 findings); task detail
  only ever lives in the job message.
- No seat checks its own work; the checker verdict is computed.
- Offline clean-container gate before any PASS.
- Secrets via environment only; nothing credential-shaped in the repo.
- Runs are hands-off once posted; factory improvements happen between runs.
