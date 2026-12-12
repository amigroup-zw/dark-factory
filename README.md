# Dark factory

Three coding-agent seats in one BAND room — planner, builder, checker —
that plan, build and check each other's work on small models, with no
human steering during a run. See `FACTORY.md` for the design and
`mandates/` for each seat's standing instruction.

## Run

```bash
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.txt
cp agent_config.example.yaml agent_config.yaml   # fill in BAND IDs/keys
export GEMINI_API_KEY=...                        # and/or OPENCODE_API_KEY
.venv/bin/python seats.py planner &
.venv/bin/python seats.py builder &
.venv/bin/python seats.py checker &
```

Then post a job in the room mentioning the Planner Agent.

## Checks

```bash
python3 check_mandate.py mandates/*.md   # mandates stay generic
python3 -m pytest tests/                 # routing, verdicts, cost ledger
scripts/offline_check.sh                 # clean container, no network
```

Every seat reply ends with a running cost summary from the ledger, so a
finished run states what it cost and on which small models.
