# Requirements and Capacity Estimation

## 1. Problem

A university campus has a few hundred bookable rooms: lecture halls, seminar rooms, library
group-study rooms, computer labs. Today they are booked through shared spreadsheets and chat
messages, which leads to:

- **double bookings**: two groups show up for the same room at the same time;
- **ghost bookings**: a room is reserved "just in case", nobody comes, and the room stays empty;
- **unfair hoarding**: one person reserves many slots during exam weeks;
- **no maintenance coordination**: a room is closed for repairs but still bookable.

**Campus Room Booking** is a containerized, multi-replica backend that provides a single source of
truth for room availability. It guarantees no overlapping bookings even under concurrent requests
from many replicas, safe client retries, automatic release of no-shows, and a per-user quota.

**Actors:** `user` (student or staff: search, book, check in, cancel) and `admin` (manage buildings
and rooms, block rooms for maintenance, see all bookings and utilization).

## 2. Functional requirements

| ID | Requirement | Endpoint(s) | Acceptance criteria |
|---|---|---|---|
| FR-01 | Registration and login | `POST /auth/register`, `POST /auth/login`, `GET /auth/me` | Email unique case-insensitively; password ≥ 8 chars with a letter and a digit; login returns a JWT valid 60 min |
| FR-02 | Role-based access | all `/admin/*` | `user` gets 403 on admin endpoints; no self-assigned roles at registration |
| FR-03 | Catalog management | `POST /admin/buildings`, `POST /admin/rooms`, `PATCH /admin/rooms/{id}` | Admin creates buildings and rooms with equipment; can change capacity or deactivate a room |
| FR-04 | Room search | `GET /rooms` | Filter by building, min capacity, required equipment (AND), and "free for the whole period"; paginated |
| FR-05 | Day schedule | `GET /rooms/{id}/schedule?date=` | Busy intervals of one room for one campus day (cached, ≤ 30 s stale) |
| FR-06 | Create booking | `POST /bookings` | Requires `Idempotency-Key`; 15-min slots, 30–180 min long, 08:00–22:00 Almaty time, ≤ 14 days ahead, attendees ≤ capacity; overlap → `409 SLOT_TAKEN` |
| FR-07 | Per-user quota | `POST /bookings` | At most 3 upcoming active bookings per user (admins exempt) → `409 QUOTA_EXCEEDED` |
| FR-08 | Cancel booking | `POST /bookings/{id}/cancel` | Owner until 30 min before start; admin any time (owner notified); repeating is safe |
| FR-09 | Check-in | `POST /bookings/{id}/check-in` | Owner only, from 10 min before to 15 min after the start |
| FR-10 | No-show release | worker | Confirmed bookings without check-in 15 min after start become `no_show`; the rest of the slot becomes bookable |
| FR-11 | Maintenance blocks | `POST /admin/rooms/{id}/blocks` | Admin blocks a room for ≤ 7 days; conflicts → 409 with the list, or `force=true` cancels them and notifies owners atomically |
| FR-12 | Notifications | `GET /notifications/me`, worker | Every state change that affects a user creates a notification in the same transaction; the worker delivers it |
| FR-13 | My bookings / admin listing | `GET /bookings/me`, `GET /bookings/{id}`, `GET /admin/bookings` | Filters by status, upcoming, room, date; others' bookings return 404 |
| FR-14 | Utilization stats | `GET /admin/stats?date=` | Bookings by status, booked hours vs open hours, no-show rate |
| FR-15 | Health | `GET /health` | Shows the answering replica and DB/cache status; 503 when PostgreSQL is down |

## 3. Non-functional requirements (measurable)

| ID | Quality | Target | How it is verified | Result |
|---|---|---|---|---|
| NFR-01 | Correctness under concurrency | 0 overlapping active bookings of one room, ever | `test_concurrency.py` (25-thread race, partial overlaps, block vs bookings), `fault_injection.sh` step 2 and 7 | 0 overlaps |
| NFR-02 | Latency | p95 < 300 ms for all endpoints at 30 concurrent users on 2 replicas | `scripts/bench.py` | p95 114 ms (2 vCPU); **603 ms on the i3 laptop: not met there** |
| NFR-03 | Throughput | ≥ 300 req/s on the mixed workload with 2 replicas | `scripts/bench.py` | 619 req/s (2 vCPU); 79 req/s on the i3 laptop |
| NFR-04 | Availability | Loss of 1 backend replica: 0 failed reads. Redis outage: 0 failed requests | `fault_injection.sh` steps 4 and 5, `test_faults.py` | 10/10 reads, 0 errors, also on real Docker |
| NFR-05 | Recovery | After a PostgreSQL restart the API is healthy again within 30 s, with no manual action | `fault_injection.sh` step 6 (`pool_pre_ping`, restart policies) | recovered |
| NFR-06 | Retry safety | A retried `POST` with the same `Idempotency-Key` never creates a second booking | `test_idempotency.py`, `test_concurrency.py` (10 parallel retries) | 1 booking |
| NFR-07 | Security | bcrypt password hashes; JWT 60 min; every admin route rejects `user` (403); unknown request fields rejected (422) | `test_auth.py`, `test_bookings.py` | pass |
| NFR-08 | Testability | Line coverage ≥ 85% (enforced in `pytest.ini`) | `pytest --cov` | 99% |
| NFR-09 | Reproducibility | Clean clone → `docker compose up` → healthy stack with schema and seed data | CI job `compose-smoke` | — (runs in CI) |
| NFR-10 | Staleness bound | Schedule cache at most 30 s stale (`SCHEDULE_CACHE_TTL`) | `test_faults.py::test_stale_cache_cannot_cause_double_booking` | bounded |

## 4. Capacity estimation

### 4.1 Assumptions

| Quantity | Value | Reasoning |
|---|---|---|
| Registered users | 16,000 | ~15k students + ~1k staff |
| Daily active users | 3,000 (~20%) | most students book rarely, group work peaks before exams |
| Bookable rooms | 300 | |
| Open hours | 14 h/day (08–22) | |
| Average booking length | 1.5 h | |
| Schedule views per active user per day | 20 | browsing several rooms and days before booking |
| Bookings per active user per day | ~1 | |

### 4.2 Request rates

- **Writes (bookings):** 300 rooms × 14 h ÷ 1.5 h ≈ **2,800 slots/day**, so writes are bounded by
  physical capacity at about 3,000 per day. Average: 3,000 ÷ 50,400 s (14 h) ≈ 0.06 req/s.
  **Peak:** at the start of exam week ~500 users try to book within one minute, about **8 writes/s**,
  heavily contended on popular rooms. Design target: **50 writes/s**.
- **Reads:** 3,000 × 20 = 60,000 schedule reads/day, plus searches (~20,000) ≈ 80,000 reads/day.
  If 20% arrive in the busiest hour: 16,000/h ≈ 4.4 req/s on average, ×10 for bursts ≈ **45 reads/s**.
  Design target: **300 reads/s** (read:write ≈ 10:1 and up).
- **Measured:** 2 replicas served **619 req/s** (70% reads, 20% search, 10% writes) with p95 114 ms,
  so the deployment has more than 10× headroom over the design targets.

### 4.3 Storage (PostgreSQL)

| Table | Row size (with indexes, approx.) | Rows per year | Per year |
|---|---|---|---|
| bookings | ~500 B | 3,000 × 365 ≈ 1.1 M | ~550 MB |
| booking_events | ~150 B | ~2.5 per booking ≈ 2.7 M | ~400 MB |
| notifications | ~300 B | ~1.5 per booking ≈ 1.6 M | ~500 MB |
| idempotency_keys | ~400 B | kept 24 h ≈ 3,000 rows | < 2 MB (constant) |
| users, rooms, catalog | | | < 20 MB |

**Total ≈ 1.5 GB per year.** One PostgreSQL node handles this easily. Notifications and events
are the archival candidates after a semester ends.

### 4.4 Cache (Redis)

One schedule entry ≈ 1 KB × 300 rooms × 15 days of horizon ≈ 4,500 keys ≈ **5 MB**.
The container is capped at 64 MB with `allkeys-lru`, which leaves room for 10× growth.

## 5. Scope and limitations

- Single PostgreSQL primary (no replica failover). This is a deliberate CP choice; see `cap-pacelc.md`.
- The notification channel is a logged stub (e-mail/SMS integration is out of scope). The outbox
  pattern makes adding one a change to `jobs.deliver()` only.
- One campus time zone (`CAMPUS_TZ`, default Asia/Almaty).
