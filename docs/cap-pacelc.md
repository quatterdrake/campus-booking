# CAP / PACELC, Consistency and Fault Tolerance

## 1. Where the system sits

**PACELC classification: PC/EC for bookings, PA/EL for schedule reads.**

| Data path | Under a partition (P) | Else, normal operation (E) | Why |
|---|---|---|---|
| Booking writes (create, cancel, check-in, blocks, no-show) | **C**: refuse with `503` | **C**: synchronous single-primary commit | A double booking is the one failure the product exists to prevent |
| Schedule reads (`GET /rooms/{id}/schedule`) | **A**: served from PostgreSQL if Redis is unreachable | **L**: served from Redis, may be ≤ 30 s stale | Showing a slot as free for a few seconds is harmless, because the write path re-checks |
| Search (`GET /rooms`) | **C**: 503 if PostgreSQL is unreachable | **C**: always from PostgreSQL | The availability filter must reflect committed bookings |

### Network partitions this deployment can actually have

1. **Backend replica ↔ PostgreSQL.** The replica cannot reach the database. It answers `503` with
   `Retry-After: 2` (handler in `app/errors.py`), and `/health` returns 503, so the Docker
   healthcheck marks it unhealthy and nginx's `proxy_next_upstream http_503` routes GETs to
   another replica. **No replica ever guesses availability from memory.**
2. **Backend replica ↔ Redis.** Cache calls time out after 300 ms, and every cache function is
   fail-open (`app/cache.py`), so the request continues against PostgreSQL. Correctness is unaffected,
   latency roughly doubles (`reports/README.md`: 619 → 325 req/s).
3. **nginx ↔ one replica.** The replica is skipped, and idempotent requests are retried on another one.
   POSTs are never retried by nginx. The client retries them with the same `Idempotency-Key`.

## 2. Why CP for bookings

The invariant is: *two active bookings of the same room never overlap.* The invariant spans rows
(two different bookings), so it cannot be protected by a per-row compare-and-swap on independent
replicas. An AP design (multi-leader, accept writes on both sides of a partition, merge later)
would need conflict resolution after the fact, which means telling a group *after* they arrived
that their room was given to someone else. That is the product failure we exist to prevent.

So all booking writes go to **one PostgreSQL primary** and the invariant is enforced **by the
database itself**:

```sql
ALTER TABLE bookings ADD CONSTRAINT ex_bookings_no_overlap
EXCLUDE USING gist (room_id WITH =, tstzrange(starts_at, ends_at, '[)') WITH &&)
WHERE (status IN ('confirmed', 'checked_in'));
```

- Enforcement does not depend on application code, the number of replicas, or the isolation level.
- The half-open range `[)` lets 10:00–11:00 and 11:00–12:00 coexist.
- The partial `WHERE` means cancelled / no-show rows stop blocking the slot immediately.
- Two concurrent inserts for overlapping ranges: the second one waits for the first transaction;
  after COMMIT it fails with SQLSTATE `23P01`, which we map to `409 SLOT_TAKEN`.

**Cost of the choice:** if PostgreSQL is down, nobody can book (availability loss). Mitigation:
`restart: unless-stopped`, `pool_pre_ping=True` (connections are re-established after a restart
without failing requests), and the `Retry-After` header plus idempotency keys make client retries safe.

## 3. Why EL for schedule reads

The schedule is the hottest endpoint (70% of traffic in the benchmark). It is cached in Redis with
a 30-second TTL and **version-based invalidation**: every committed write does
`INCR room_ver:{room_id}`, so every cached key for that room becomes unreachable at once.

What can go wrong and why it is acceptable:

| Anomaly | When | Effect | Why acceptable |
|---|---|---|---|
| Stale "free" slot | Invalidation lost (Redis blip right after COMMIT) | Schedule shows a taken slot as free for ≤ 30 s | Booking it returns `409 SLOT_TAKEN`: the write path never trusts the cache (`test_stale_cache_cannot_cause_double_booking`) |
| Stale "busy" slot | Same | A cancelled slot looks busy for ≤ 30 s | Mild inconvenience |
| Cold cache | Redis restarted | Every read hits PostgreSQL until it refills | Measured: still 325 req/s, p95 222 ms, no errors |

## 4. Concurrency control inside PostgreSQL

Isolation level: **READ COMMITTED** (PostgreSQL default). We do not rely on SERIALIZABLE, so there
are no serialization-failure retry loops. Each race is closed by an explicit mechanism:

| Race | Mechanism | Lock mode |
|---|---|---|
| Two users, overlapping periods, same room | EXCLUDE constraint (above) | GiST index entry check |
| Same user, parallel requests, quota 3 | lock the user row, then count | `FOR NO KEY UPDATE` on `users` |
| Admin deactivates a room during a booking | booking holds the room row in share mode; deactivation needs an exclusive lock | `FOR SHARE` vs `FOR UPDATE` on `rooms` |
| Maintenance block vs new bookings | block takes the room exclusively, then cancels overlaps, then inserts | `FOR UPDATE` on `rooms` + `FOR NO KEY UPDATE` on overlapping bookings |
| Cancel vs check-in vs no-show on one booking | every transition locks the booking row first | `FOR NO KEY UPDATE` on `bookings` |
| Two worker replicas, same no-shows | claim disjoint batches | `FOR UPDATE SKIP LOCKED` |

### A deadlock the tests found

The first version locked the user row with `FOR UPDATE`. `test_same_user_parallel_requests_cannot_exceed_quota`
failed with `DeadlockDetected`. The cause: the `INSERT INTO idempotency_keys` that runs first has
a foreign key to `users`, so PostgreSQL takes `FOR KEY SHARE` on the user row. Two parallel
transactions both held KEY SHARE and both wanted to upgrade to `FOR UPDATE`, which conflicts with
KEY SHARE, so each waited for the other.

The fix was **`FOR NO KEY UPDATE`**. It still conflicts with itself, so quota checks stay
serialized, but it is compatible with the `FOR KEY SHARE` taken by foreign-key checks. It is also
the semantically correct mode: we never change a user's primary key. The same mode is now used for
booking state transitions.

## 5. Idempotency (safe retries)

**Problem:** a client sends `POST /bookings`, the server commits, the response is lost (timeout,
replica killed). Did the booking happen? Without protection, a retry either creates a duplicate
(for a different slot) or gets a confusing `409` for its own booking.

**Design (`app/idempotency.py`):** the `Idempotency-Key` header is required on mutating booking
endpoints. The key is claimed with
`INSERT … ON CONFLICT (user_id, key) DO NOTHING` **inside the same transaction** as the booking:

| Situation | What happens |
|---|---|
| First request | INSERT wins → booking is created → response stored in the same row → one COMMIT for both |
| Retry after success | INSERT conflicts → stored `(201, body)` is returned unchanged, nothing executes |
| Retry with a different body | stored SHA-256 request hash differs → `422 IDEMPOTENCY_KEY_REUSED` |
| Duplicate arrives while the first is still running | its INSERT blocks on the unique index; after the first COMMIT it replays, after a ROLLBACK it executes itself |
| First request failed (409/422/503) | the key rolled back with it → a retry executes again (it may now succeed) |
| Retry arrives after the booking start | replay happens **before** rule validation, so it still gets the original 201, not `IN_PAST` |

Keys are scoped per user (two users can use the same key) and purged by the worker after 24 h.
Cancel and check-in are idempotent by state: repeating them returns the current state with 200.

## 6. Other fault-tolerance decisions

- **Transactional outbox.** A notification row is written in the same transaction as the state
  change, so it can never be lost or sent for a rolled-back booking. The worker delivers
  at-least-once and marks a row `failed` after 5 attempts.
- **Stateless replicas.** JWT is verified locally with a shared secret, so any replica serves any
  user and a replica restart loses nothing.
- **Startup ordering.** `db` healthy → `migrate` (Alembic + seed) completes → `backend` and `worker`
  start → `backend` healthy → `nginx`. Redis is only `service_started`, because the API works without it.
- **Bounded waits.** DB connect timeout 3 s, Redis 0.3 s, nginx connect 2 s / read 15 s.

## 7. Verified by

| Claim | Evidence |
|---|---|
| Exactly one winner per slot | `test_concurrency.py::test_25_users_race_for_one_slot_exactly_one_wins`, fault script step 2 |
| Quota holds under parallel requests | `test_same_user_parallel_requests_cannot_exceed_quota` |
| Parallel retries → one booking | `test_parallel_retries_with_same_key_create_one_booking` |
| Redis down → still correct | `test_faults.py`, fault script step 5 |
| PostgreSQL down → 503, then safe retry | `test_postgres_down_returns_503_with_retry_after`, fault script step 6 |
| Replica down → reads unaffected | fault script step 4 |
| Two workers never double-process | `test_two_workers_release_each_no_show_once` |
