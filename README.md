# Dark Factory — a factory that checks its own work

Three coding-agent seats in one BAND room — **Architect Lead** (planner),
**Code Author** (builder), **Code Reviewer** (checker) — that plan, build and
verify a service end to end on small, free-tier models, with no human steering
during a run.

The design bet: **the LLM proposes, the harness disposes.** Models write code;
deterministic code decides whether it is done.

## How a run flows

1. A job is posted in the BAND room mentioning the planner.
2. The planner writes a contract-first plan: one stage, named resources,
   fields, endpoints, and what "done" means.
3. The builder implements the stage. A deterministic harness writes the
   files, runs the tests and a smoke check, and feeds exact failure evidence
   back for up to three self-repair attempts.
4. If the model still cannot land it, a deterministic contract-to-service
   code generator produces a working stdlib-only service (http.server +
   sqlite3) from the contract — zero model calls. The factory almost cannot
   stall.
5. The checker does not opine. Its PASS is computed: pytest, smoke checks,
   an adversarial probe, a contract probe of every named endpoint, fuzzing
   of every write endpoint with edge payloads (any 500 = FAIL), and an
   offline clean-container gate (`--network none`), a 50-way concurrency/latency probe, and coverage gaps: behaviours named in the job that no test or probe exercised.
6. A failed stage loops back with findings (capped, then escalated to the
   planner to split the stage). Only a computed PASS closes the job.
7. Every seat reply carries a running cost ledger, and each run emits an
   `EVIDENCE.md` bundle: job, harness evidence, costs, delivered files.

## Models: small and pooled

No frontier model anywhere. The brain pools free/small providers so no single
rate limit can kill a run:

- Primary: Gemini Flash-Lite
- Fallbacks: Groq (gpt-oss-120b), SambaNova, OpenRouter, OpenCode free models
- Floor: the deterministic code generator (no model at all)

A rehearsal run (planner → builder → checker → DONE, tests passing) completed
in ~16 seconds for roughly $0.0003. Cheap runs are a feature: the factory can
be run, measured and improved repeatedly inside the build week.

## Rules the factory keeps

- **Mandates stay generic.** Task detail lives in the job message, never in a
  seat mandate. `check_mandate.py` lints mandates for task-specific detail.
- **No seat marks its own work as checked.** The checker re-runs everything
  independently, and its verdict is computed, not sampled.
- **Every handover carries evidence:** files changed, commands run, test
  output, cost so far.
- **Offline by construction.** Services are stdlib-first and must build and
  run from a clean container with no outbound network — tested before any
  PASS, not assumed.
- **No secrets in the repo.** Keys come from environment variables only.

## Run it

```bash
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.txt
cp agent_config.example.yaml agent_config.yaml   # fill in BAND IDs/keys
export GEMINI_API_KEY=...                        # optional fallbacks: GROQ_API_KEY, SAMBANOVA_API_KEY, OPENROUTER_API_KEY
.venv/bin/python seats.py planner &
.venv/bin/python seats.py builder &
.venv/bin/python seats.py checker &
```

Then post a job in the BAND room mentioning the planner seat.

## Checks

```bash
python3 check_mandate.py mandates/*.md   # mandates stay generic
python3 -m pytest tests/                 # routing, verdicts, cost ledger
scripts/offline_check.sh                 # clean container, no network
```

## Layout

| File | What it does |
| --- | --- |
| `seats.py` | The three BAND seats, @mention handoffs, deterministic routing |
| `brain.py` | Pooled small-model brain with provider fallback |
| `harness.py` | Writes builder files, runs pytest/smoke, self-repair loop |
| `codegen.py` | Deterministic contract-to-service generator (zero-LLM floor) |
| `factory_core.py` | Routing, verdicts, cost ledger |
| `contract.py` | Spec-to-checklist extraction; coverage-gap reporting |
| `probes.py` | Generic black-box probes: concurrency/latency, hard-kill persistence, request replay, caller refusal, strict validation |
| `evidence_bundle.py` | Builds the per-run `EVIDENCE.md` |
| `check_mandate.py` | Lints mandates for task-specific detail |
| `mandates/` | Generic standing instruction per seat |
| `scaffolds/` | Stdlib-only service scaffold for offline builds |

See `FACTORY.md` for the design rationale.
