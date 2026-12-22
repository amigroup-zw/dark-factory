# Factory design

## Claim

LLM proposes, harness disposes. A stage is done when evidence says so —
tests rerun by a seat that did not write the code, a clean container run
with `--network none`, a verdict computed from that evidence — not when a
model says it looks finished.

## The failure we designed against

An LLM judge declaring PASS because the output looks complete: nothing run,
nothing probed, the builder grading its own homework. Every rule below
exists to make PASS expensive to fake and cheap to verify.

## Seats

Three Band Desktop seats (OpenCode, default model), mandates in `mandates/`:

| Seat | Owns | Never does |
|---|---|---|
| Factory Lead | Stage plan, dispatch, closing summary | Write code; check results |
| Factory Builder | Implementing one scoped stage, running its tests, committing | Decide scope; mark its own work checked |
| Factory Checker | Independent verification: rerun tests, read diff, probe spec section by section | Fix code; trust the Builder's summary |

Handoffs are single @mention messages naming the stage, expected result,
shared repo, exact committed revision, and the test that must pass. A
handoff is not complete until the receiving seat is mentioned by handle.
A stage is not closed on the Builder's word alone.

## Deterministic equipment

- pytest suites shipped inside each stage (`stage-*/tests/`), rerun by the
  Checker, not quoted from the Builder.
- Clean-container verification: `docker run --network none`, in-container
  `/health` probe (Stage 1 Checker evidence: 200).
- Spec-coverage probing: behaviours with no test or probe are reported as
  coverage gaps, not passed over in silence.
- Exact-revision handoffs: the Checker verifies the committed revision named
  in the handoff, so verified code and shipped code are the same code.
- Cost ledger: `usage.json` (this run: $0.00 recorded, token usage not
  exposed by the harness — stated, not estimated).

## Rules kept

- Mandates are generic; all task detail lived in the per-stage human dispatch.
- Stages in order; a later stage's material is not handed over before the
  current stage is final; a finished stage is not changed once the next starts.
- Secrets via environment only; none in this repo (secret-scanned at pack time).
- Hands-off after dispatch — with the honest exceptions in the README:
  minimal progress nudges and interrupting stuck seat turns during Stage 1/2
  silent-reasoning stalls. No spec steering was sent in any intervention.

## Known weakness (observed, not hypothetical)

Long silent-reasoning turns: seats consumed CPU for 45–165 minutes with no
room post, no commit, and no file write, in both stages. Recovery required
human nudges and process interrupts. Next iteration: enforced commit-and-post
heartbeat per small chunk, plus a no-output watchdog that interrupts a turn
automatically. Stage 2's code and tests survived this (75 passed); its
Checker verdict did not happen in time, so Stage 2 is reported partial.
The extra-day close-out attempt ended the same way and then harder: the
Lead turn stalled silent again, and the Checker turn terminated on
OpenCode's free usage limit (23:24 CET, 21 Dec) with no verdict posted.
A factory on a free tier needs a usage budget per seat and a fallback
model/provider, or the checker seat can simply stop existing mid-verdict.
