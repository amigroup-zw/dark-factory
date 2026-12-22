# LLM proposes, harness disposes: a factory that proves its work

Dark Factory submission — **honest partial**. Stage 1 is complete and passed.
Stage 2 is built and its tests pass, but it was **not** closed with a Checker
PASS. Stages 3 and 4 were not dispatched. We report that plainly rather than
dressing a partial run up as a finished one.

## Stage reached

| Stage | Status | Evidence |
|---|---|---|
| Stage 1 | **Complete — PASS** (closed by Factory Lead, Mon 21 Dec 2026 02:48 CET, final commit `b4f4fc3`) | 63 pytest passed; Checker ran the container with `docker run --network none` and got `/health` 200 in-container; a defect was found, fixed, and re-verified before PASS |
| Stage 2 | **Partial — not closed PASS** (dispatched Mon 21 Dec 08:11 CET; commits `51b5bbf`, `f3e64ff`, WIP recovery checkpoint `8809947`) | 75 pytest passed (verified on the run PC 12:41 CET and re-verified locally when this pack was assembled); no Checker verdict / docker evidence was posted before the pack cut-off |
| Stages 3–4 | **Not dispatched** | — |

## The factory

Three Band Desktop seats, each running OpenCode (default model), with
seat-named generic mandates in [`mandates/`](mandates/):

- **Factory Lead** — plans, splits the job into stages, dispatches, closes.
  Writes no code, checks nothing itself.
- **Factory Builder** — implements one stage at a time, runs its tests,
  hands over with the exact committed revision. Never marks its own work checked.
- **Factory Checker** — independently reruns tests, reads the diff, probes
  the specification section by section. Verdict is computed from evidence it
  gathered itself — PASS/FAIL is the first line, evidence underneath.

No seat checks its own work. Task detail lives only in the human dispatch
message for each stage; the mandates are generic and contain no task content.

## What actually happened (including the bad parts)

- Sun 20 Dec 15:22 CET: fresh BAND room (exactly the three seats), fresh
  result repo, OBS recording started before dispatch. Stage 1 dispatched
  15:28 CET.
- Stage 1 Builder then went silent-reasoning for hours (no room message after
  15:42, one commit `6a05c4c`). One minimal human nudge was sent at 18:44 CET
  ("continue and commit and post your current progress") — no spec steering.
  Stage 1 then completed overnight and passed (above). The Checker caught a
  defect, it was fixed and re-verified — that catch is the design working.
- Stage 2 dispatched Mon 08:11 CET. Lead dispatched to Builder 08:15;
  commits `51b5bbf` and `f3e64ff` landed by ~08:29. Then the same failure:
  silent-reasoning stalls across seats — no room message after 08:15 despite
  a 09:26 nudge, a 10:17 recovery message to the Lead, interrupting the stuck
  Builder turn (~11:02) and a resume dispatch (11:03), interrupting Lead and
  Builder turns again at 12:07, and a single-task dispatch to the Checker at
  12:11. The WIP was checkpoint-committed as `8809947` and its 75 tests pass,
  but no seat posted a Stage 2 verdict. We chose to pack honestly at the
  cut-off instead of claiming a PASS nobody computed.
- Extra day (deadline moved to Tue 22 Dec 18:00 CET): `room.json` was
  replaced with the real full BAND session export, unchanged (exported
  Mon 21 Dec 16:06 CET, 1,701 messages). A Stage 2 close-out was dispatched
  to the Lead at 16:18 CET; that turn went silent for 102 minutes and was
  interrupted. The verdict task was dispatched directly to the Checker at
  18:01 CET; the Checker turn errored at 23:24 CET with OpenCode's free
  usage limit reached, posting no verdict. No seat was running after that,
  Stage 3 was never dispatched, and Stage 2 remains partial — the outcome
  above did not change. A final transcript re-export was attempted on
  Tue 22 Dec, but Band Desktop produced no dialog or file, so `room.json`
  remains the 21 Dec full export unchanged; it therefore does not contain
  the two extra-day dispatch messages or the Checker's limit error, which
  are disclosed here instead of being edited into the export.

Lesson we take from this run: the checker design caught a real defect in
Stage 1, but long silent-reasoning turns with no intermediate commits or room
posts are the factory's weak point. The fix we would make next is enforced
small chunks with a commit-and-post heartbeat per chunk, and a watchdog that
interrupts a seat turn after a fixed no-output budget instead of a human
noticing hours later.

## Cost

**$0.00 metered cost recorded.** All three seats ran OpenCode's default model
on Band Desktop; no per-token usage figures were exposed to us, so token
usage is **unknown** and we do not invent a number. See
[`usage.json`](usage.json).

## Run it

Each stage is a self-contained FastAPI service:

```bash
cd stage-1        # or stage-2
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pytest -q         # stage-1: 63 passed · stage-2: 75 passed
docker build -t exposure-stage1 .
docker run --rm -p 8080:8080 -e PORT=8080 -v exposure-data:/data --network none exposure-stage1
```

See `stage-1/RUN.md` / `stage-2/RUN.md` for details.

## Contents

- `FACTORY.md` — factory design and rules
- `mandates/` — the three seat mandates (generic; no task detail)
- `room.json` — full BAND session export, unchanged (21 Dec 16:06 CET; see
  extra-day note above)
- `usage.json` — cost ledger (honest: $0.00 recorded, usage unknown)
- `stage-1/` — complete, PASS
- `stage-2/` — partial, tests green, not closed PASS
