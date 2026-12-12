# Factory

A small dark factory: three coding-agent seats in one BAND room that plan, build and check each other's work with no human steering during a run.

## Seats

| Seat | Mandate | Role |
| --- | --- | --- |
| Planner | `mandates/planner.md` | Splits the job into ordered stages, defines "done" per stage |
| Builder | `mandates/builder.md` | Implements one stage, runs its test, hands over with evidence |
| Checker | `mandates/checker.md` | Reruns tests independently, passes or sends back with findings |

A job is posted to the planner. Stages flow planner → builder → checker, and a failed stage loops back to the builder with the checker's findings. The planner closes the job only after the checker passes the final stage.

## Models

Small models by design: every seat runs a small, inexpensive model through an API, so a full run costs little and can be repeated. Seats can share a model; mandates, not model size, separate the roles.

## Rules the factory keeps

- Mandates stay generic. Task detail lives in the job message, never in a mandate.
- No seat marks its own work as checked.
- Every handover carries evidence: files changed, commands run, test output.
- The service must build and run from a clean container with no outbound network. This is tested before submission, not assumed.
- No API keys or credentials in the repository. Environment variables only.
