# Low-Level Design

Rendered diagrams: [`lld-class.png`](lld-class.png), [`lld-state.png`](lld-state.png),
[`lld-seq-booking.png`](lld-seq-booking.png), [`lld-seq-retry.png`](lld-seq-retry.png),
[`lld-seq-worker.png`](lld-seq-worker.png).

## 1. Layers

```
routers/   HTTP only: parse, validate (schemas), authorize (deps), map status codes
services/  business logic; every public function = one DB transaction
  rules.py     pure functions, no I/O (unit-tested in isolation)
  bookings.py  write path for bookings, blocks, stats
  catalog.py   buildings, rooms, search, schedule (+ cache)
  jobs.py      worker jobs
idempotency.py, cache.py, security.py, clock.py   cross-cutting helpers
models.py / migrations/   persistence
```

Dependencies point downward only. `rules.py` imports nothing but `config` and `errors`, which is
why the cancellation and check-in policies can be tested without a database.

## 2. Class / module diagram

```mermaid
classDiagram
    direction LR

    class BookingsRouter {
        <<routers/bookings.py>>
        +POST /bookings
        +GET /bookings/me
        +GET /bookings/id
        +POST /bookings/id/cancel
        +POST /bookings/id/check-in
    }
    class AdminRouter {
        <<routers/admin.py>>
        +POST /admin/buildings
        +POST /admin/rooms
        +PATCH /admin/rooms/id
        +POST /admin/rooms/id/blocks
        +GET /admin/bookings
        +GET /admin/stats
    }
    class RoomsRouter {
        <<routers/rooms.py>>
        +GET /buildings
        +GET /rooms
        +GET /rooms/id
        +GET /rooms/id/schedule
    }
    class AuthRouter {
        <<routers/auth.py>>
        +POST /auth/register
        +POST /auth/login
        +GET /auth/me
    }
    class Deps {
        <<deps.py>>
        +current_user(token) CurrentUser
        +require_admin(user) CurrentUser
        +idempotency_key(header) str
    }
    class CurrentUser {
        +int id
        +str role
        +is_admin() bool
    }
    class BookingService {
        <<services/bookings.py>>
        +create_booking(user, data, key) (status, body)
        +cancel_booking(user, id) dict
        +check_in(user, id) dict
        +create_block(admin, room_id, data, key) (status, body)
        +list_user_bookings(...) list
        +list_all_bookings(...) list
        +stats_for_day(session, day) dict
        -_insert_booking(session, booking)
        -_visible_booking(session, user, id, lock)
    }
    class CatalogService {
        <<services/catalog.py>>
        +search_rooms(filters) list
        +room_schedule(session, room_id, day) dict
        +create_building(data)
        +create_room(data)
        +update_room(room_id, patch)
    }
    class Rules {
        <<services/rules.py, pure>>
        +validate_booking_period(start, end, now, s)
        +validate_block_period(start, end, now)
        +check_capacity(attendees, capacity)
        +cancellation_decision(status, start, now, is_admin, s) str
        +check_in_decision(status, start, end, now, s) str
        +no_show_cutoff(now, s) datetime
    }
    class Idempotency {
        <<idempotency.py>>
        +claim(session, user_id, key, endpoint, payload) replay or None
        +store(session, user_id, key, status, body)
        +request_hash(payload) str
    }
    class Cache {
        <<cache.py, fail-open>>
        +get_schedule(room_id, day) dict or None
        +put_schedule(room_id, day, value)
        +invalidate_room(room_id)
        +ping() bool
    }
    class Jobs {
        <<services/jobs.py>>
        +release_no_shows(batch) list
        +dispatch_notifications(batch) int
        +purge_idempotency_keys() int
        +deliver(session, notification)
    }
    class Worker {
        <<worker.py>>
        +tick(n)
        +main()
    }
    class DomainError {
        +int status_code
        +str code
        +str message
    }

    BookingsRouter ..> Deps
    AdminRouter ..> Deps
    RoomsRouter ..> Deps
    AuthRouter ..> Security
    Deps ..> CurrentUser : creates
    Deps ..> Security : decode_token
    BookingsRouter ..> BookingService
    AdminRouter ..> BookingService
    AdminRouter ..> CatalogService
    RoomsRouter ..> CatalogService
    BookingService ..> Rules
    BookingService ..> Idempotency : same transaction
    BookingService ..> Cache : invalidate after COMMIT
    CatalogService ..> Cache : read-through
    Worker ..> Jobs
    Jobs ..> Rules
    Jobs ..> Cache
    Rules ..> DomainError : raises
    Idempotency ..> DomainError : raises

    class Security {
        <<security.py>>
        +hash_password(pw) str
        +verify_password(pw, hash) bool
        +create_token(user_id, role) str
        +decode_token(token) dict
    }
```

ORM entities (`models.py`) mirror the ERD in [`erd.md`](erd.md): `User`, `Building`, `Room`,
`Equipment`, `RoomEquipment`, `Booking`, `BookingEvent`, `IdempotencyKey`, `Notification`.

## 3. Booking state machine

```mermaid
stateDiagram-v2
    [*] --> confirmed : POST /bookings
    confirmed --> checked_in : check-in (owner, start-10m .. start+15m)
    confirmed --> cancelled : cancel (owner before start-30m, or admin)<br/>or maintenance block with force
    confirmed --> no_show : worker, no check-in by start+15m
    checked_in --> cancelled : admin only
    cancelled --> [*]
    no_show --> [*]
    checked_in --> [*] : time passes
```

Only `confirmed` and `checked_in` occupy the slot (they are the statuses in the EXCLUDE constraint's
`WHERE`). Every arrow writes one `booking_events` row. Arrows that affect someone else also write a
`notifications` row.

## 4. Sequence: two users race for the same slot

```mermaid
sequenceDiagram
    autonumber
    participant A as User A
    participant B as User B
    participant N as nginx
    participant R1 as replica 1
    participant R2 as replica 2
    participant PG as PostgreSQL
    participant RD as Redis

    par same moment
        A->>N: POST /bookings room 1, 10:00-11:00, key kA
        N->>R1: forward
        R1->>PG: BEGIN + INSERT idempotency_keys (A, kA)
        R1->>PG: SELECT room FOR SHARE
        R1->>PG: SELECT user A FOR NO KEY UPDATE + count active
        R1->>PG: INSERT booking (EXCLUDE check passes)
    and
        B->>N: POST /bookings room 1, 10:30-11:30, key kB
        N->>R2: forward
        R2->>PG: BEGIN + INSERT idempotency_keys (B, kB)
        R2->>PG: SELECT room FOR SHARE (shared, no wait)
        R2->>PG: SELECT user B FOR NO KEY UPDATE + count active
        R2->>PG: INSERT booking (EXCLUDE sees A's uncommitted row, waits)
    end
    R1->>PG: INSERT booking_events, notifications + UPDATE idempotency_keys + COMMIT
    R1->>RD: INCR room_ver:1 (invalidate)
    R1-->>A: 201 Created
    PG-->>R2: A committed, overlap, SQLSTATE 23P01
    R2->>PG: ROLLBACK (key kB rolled back too)
    R2-->>B: 409 SLOT_TAKEN
```

## 5. Sequence: lost response and client retry

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant N as nginx
    participant R as replica
    participant PG as PostgreSQL

    C->>N: POST /bookings, Idempotency-Key k1
    N->>R: forward
    R->>PG: BEGIN, claim k1, insert booking, store (201, body), COMMIT
    R--xC: response lost (timeout or replica killed)
    Note over C: Was it booked? Retry with the SAME key
    C->>N: POST /bookings, Idempotency-Key k1 (same body)
    N->>R: forward (any replica)
    R->>PG: INSERT idempotency_keys ON CONFLICT DO NOTHING, 0 rows
    R->>PG: SELECT stored status + body, compare request hash
    R-->>C: 201, identical body (same booking id), nothing re-executed
    C->>N: POST /bookings, key k1, DIFFERENT body
    N->>R: forward
    R-->>C: 422 IDEMPOTENCY_KEY_REUSED
```

## 6. Sequence: no-show release and notification delivery (worker)

```mermaid
sequenceDiagram
    autonumber
    participant W1 as worker 1
    participant W2 as worker 2
    participant PG as PostgreSQL
    participant RD as Redis
    participant P as e-mail provider

    loop every 10 s
        W1->>PG: SELECT confirmed regular bookings started before now-15m<br/>LIMIT 100 FOR NO KEY UPDATE SKIP LOCKED
        W2->>PG: same query, skips rows W1 holds
        W1->>PG: status = no_show + booking_events + notifications, COMMIT
        W1->>RD: INCR room_ver for affected rooms
        W1->>PG: SELECT pending notifications FOR UPDATE SKIP LOCKED
        W1->>P: deliver (at-least-once)
        W1->>PG: status = sent (or attempts+1, failed after 5), COMMIT
    end
```

## 7. Error model

All business errors use one shape: `{"code": "SLOT_TAKEN", "detail": "human text"}`.

| HTTP | Codes |
|---|---|
| 401 | missing, invalid or expired token; `BAD_CREDENTIALS` |
| 403 | admin role required; `NOT_OWNER` |
| 404 | `NOT_FOUND` (also for other users' bookings, so IDs cannot be enumerated) |
| 409 | `SLOT_TAKEN`, `QUOTA_EXCEEDED`, `ROOM_INACTIVE`, `CANCEL_DEADLINE_PASSED`, `INVALID_STATE`, `TOO_EARLY`, `TOO_LATE`, `BLOCK_CONFLICT`, `DUPLICATE`, `EMAIL_TAKEN` |
| 422 | schema validation; `INVALID_PERIOD`, `NOT_ALIGNED`, `TOO_SHORT`, `TOO_LONG`, `IN_PAST`, `TOO_FAR_AHEAD`, `OUTSIDE_HOURS`, `OVER_CAPACITY`, `UNKNOWN_EQUIPMENT`, `IDEMPOTENCY_KEY_REUSED` |
| 503 | `DB_UNAVAILABLE` with `Retry-After: 2` |

## 8. Configuration

All rules are environment variables with documented defaults (`app/config.py`):
`OPEN_HOUR=8`, `CLOSE_HOUR=22`, `SLOT_MINUTES=15`, `MIN_DURATION_MINUTES=30`,
`MAX_DURATION_MINUTES=180`, `MAX_DAYS_AHEAD=14`, `MAX_ACTIVE_BOOKINGS=3`,
`CANCEL_DEADLINE_MINUTES=30`, `CHECKIN_EARLY_MINUTES=10`, `CHECKIN_GRACE_MINUTES=15`,
`SCHEDULE_CACHE_TTL=30`, `IDEMPOTENCY_TTL_HOURS=24`, `JWT_TTL_MINUTES=60`, `CAMPUS_TZ=Asia/Almaty`.
