## What and why

<!-- One or two sentences. Link the requirement (FR-xx / NFR-xx) if there is one. -->

## Module

- [ ] 1 Auth / gateway / deployment
- [ ] 2 Catalog / search / cache
- [ ] 3 Storage / concurrency / idempotency
- [ ] 4 Worker / notifications / QA

## How it was tested

<!-- New or changed tests, manual checks, fault-injection steps -->

## Checklist

- [ ] `cd backend && pytest` passes locally
- [ ] Docs / OpenAPI updated if the contract changed
- [ ] Safe to retry and runs in one transaction (for write paths)
- [ ] Reviewed by another module owner
