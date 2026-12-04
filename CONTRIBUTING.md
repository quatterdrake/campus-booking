# Contributing

## Module ownership

Each module has one owner who answers for it end-to-end (code, tests, docs, defense questions).
Owners review each other's pull requests. The table in `README.md#team` is the source of truth.

## Branches

- `main` is protected: no direct pushes, merge only through a reviewed pull request with green CI.
- Feature branches: `feature/<module>-<short-topic>`, e.g. `feature/storage-exclusion-constraint`.
- Fixes: `fix/<short-topic>`. Docs only: `docs/<short-topic>`.
- Keep branches short-lived. Rebase on `main` before asking for review.

## Commits

Conventional style, imperative mood, one logical change per commit:

```
feat(bookings): reject overlapping bookings with an EXCLUDE constraint
fix(quota): lock user row FOR NO KEY UPDATE to avoid FK deadlock
test(concurrency): 25 users race for one slot
docs(cap): explain PC/EC vs PA/EL split
```

## Pull requests

A PR is mergeable when:

1. CI is green (unit + integration + concurrency tests, coverage ≥ 85%, compose smoke test).
2. At least **one approving review from another module owner** with a substantive comment:
   what you checked, a question, or a requested change. "LGTM" alone is not a review.
3. Docs are updated if the API, schema or a guarantee changed (`docs/`, `export_openapi.py`).
4. New migrations are additive and tested by `pytest` (the test suite runs `alembic upgrade head`).

Reviewer checklist:

- [ ] Does every write run in a single transaction? Are locks taken in a consistent order?
- [ ] Is the change safe to retry (idempotency key or state-based idempotency)?
- [ ] Are new inputs validated (`extra="forbid"`, bounds, formats)? Are admin routes behind `require_admin`?
- [ ] Is there a test that fails without the change?
- [ ] Does it still boot with `docker compose up` from a clean clone?

## Running locally

See `README.md#tests`. Before pushing: `cd backend && pytest`.
