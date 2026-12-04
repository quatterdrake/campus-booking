# AI-Use Statement

As required by the course policy, this file records how generative AI was used in this project.

## Tools

- **Claude (Anthropic)**, used through the Claude app.

## What it was used for

- Scaffolding the FastAPI project structure, the Alembic migration, the Docker/nginx configuration,
  the test fixtures, and the fault-injection and benchmark scripts.
- Drafting service code for the booking write path, the worker jobs and the cache layer, and the
  tests that exercise them.
- Drafting documentation (requirements, HLD, LLD, ERD rationale, CAP/PACELC) and the Mermaid diagrams.

## What the team is responsible for

- Every module has an owner (see `README.md#team`) who has read, run and can explain the code,
  including the locking decisions in `services/bookings.py` and the trade-offs in `docs/cap-pacelc.md`.
- All test results, fault-injection logs and benchmark numbers in `reports/` are raw output of real
  runs and are not edited. Each file states the environment it was measured in.
- Changes to `main` go through pull requests reviewed by another module owner.

## Notable finding during development

The concurrency test suite caught a real deadlock: an `INSERT` into `idempotency_keys` takes a
`FOR KEY SHARE` lock on the user row (foreign-key check), which conflicted with a later
`SELECT … FOR UPDATE` on the same row from a parallel request. It was fixed by switching to
`FOR NO KEY UPDATE`. The analysis is in `docs/cap-pacelc.md`, section 4.
