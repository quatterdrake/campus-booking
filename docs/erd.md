# Entity-Relationship Diagram and Schema Rationale

Schema source of truth: [`backend/migrations/versions/0001_initial.py`](../backend/migrations/versions/0001_initial.py).
9 tables, all in 3NF. Rendered diagram: [`erd.png`](erd.png).

```mermaid
erDiagram
    users ||--o{ bookings : "makes"
    users ||--o{ booking_events : "acts in"
    users ||--o{ idempotency_keys : "owns"
    users ||--o{ notifications : "receives"
    buildings ||--|{ rooms : "contains"
    rooms ||--o{ room_equipment : "has"
    equipment ||--o{ room_equipment : "installed in"
    rooms ||--o{ bookings : "is booked by"
    bookings ||--|{ booking_events : "history"
    bookings ||--o{ notifications : "about"

    users {
        bigint id PK
        varchar email UK "unique on lower(email)"
        varchar password_hash "bcrypt"
        varchar full_name
        varchar role "CHECK user|admin"
        timestamptz created_at
    }
    buildings {
        int id PK
        varchar code UK
        varchar name
        varchar address
    }
    rooms {
        int id PK
        int building_id FK
        varchar number "UNIQUE(building_id, number)"
        smallint capacity "CHECK 1..1000"
        bool is_active
    }
    equipment {
        int id PK
        varchar code UK
        varchar name
    }
    room_equipment {
        int room_id PK, FK
        int equipment_id PK, FK
        smallint quantity "CHECK > 0"
    }
    bookings {
        bigint id PK
        int room_id FK
        bigint user_id FK
        varchar kind "regular|maintenance"
        varchar title
        smallint attendees "CHECK > 0"
        timestamptz starts_at
        timestamptz ends_at "CHECK ends_at > starts_at"
        varchar status "confirmed|checked_in|cancelled|no_show"
        timestamptz checked_in_at
        timestamptz cancelled_at
        timestamptz created_at
        timestamptz updated_at
    }
    booking_events {
        bigint id PK
        bigint booking_id FK
        bigint actor_id FK "NULL = system (worker)"
        varchar from_status
        varchar to_status
        varchar reason
        timestamptz created_at
    }
    idempotency_keys {
        bigint id PK
        bigint user_id FK
        varchar key "UNIQUE(user_id, key)"
        varchar endpoint
        varchar request_hash "SHA-256 hex"
        smallint status_code
        jsonb response_body
        timestamptz created_at
    }
    notifications {
        bigint id PK
        bigint user_id FK
        bigint booking_id FK
        varchar type
        text message
        varchar status "pending|sent|failed"
        smallint attempts
        timestamptz created_at
        timestamptz sent_at
    }
```

## Normalization (up to 3NF)

- **1NF.** Every column is atomic. Equipment is **not** a comma-separated list or an array on
  `rooms`. It is a separate `equipment` table plus the `room_equipment` association table, so
  "rooms with a projector" is an indexed join and not string matching.
- **2NF.** The only composite key is `room_equipment(room_id, equipment_id)`. Its single non-key
  attribute `quantity` depends on the whole key (how many projectors *in this room*).
  The equipment name lives in `equipment`, not repeated per room.
- **3NF.** No transitive dependencies:
  - `bookings` stores `room_id` only, not the building or room number. The building is reached via
    `rooms.building_id`, so renaming a building is one UPDATE.
  - `bookings` does not store the user's email or name, so profile changes never touch bookings.
  - Booking history is not packed into a column on `bookings`. `booking_events` is a separate
    append-only table: one row per transition, with actor and reason.
- **Deliberate non-normalized data:**
  - `idempotency_keys.response_body` is a cached copy of a response. It is a snapshot by design
    (a replay must return *exactly* what the first call returned, even if the booking changed later).
  - `notifications.message` is the rendered text at the moment of the event, same reasoning.

## Integrity constraints

| Constraint | Protects against |
|---|---|
| `ex_bookings_no_overlap` EXCLUDE USING gist (room_id =, tstzrange &&) WHERE active | double booking, under any concurrency (central invariant, see `cap-pacelc.md`) |
| `ck_bookings_period` ends_at > starts_at | zero/negative-length bookings |
| `ck_bookings_status`, `ck_bookings_kind`, `ck_users_role`, `ck_notifications_status` | invalid enum values written by any code path |
| `ck_rooms_capacity`, `ck_bookings_attendees`, `ck_room_equipment_qty` | nonsense numbers |
| `uq_users_email_lower` (unique index on `lower(email)`) | `Ann@x.kz` and `ann@x.kz` becoming two accounts |
| `uq_rooms_building_number` | two "Room 101" in one building |
| `uq_idempotency_user_key` | the idempotency mechanism itself (claim via ON CONFLICT) |
| FK `ON DELETE RESTRICT` on bookings → rooms/users | deleting a room or user that has booking history |
| FK `ON DELETE CASCADE` on events/notifications → bookings | orphaned history rows |
| FK `ON DELETE SET NULL` on booking_events.actor_id | keep the audit trail if an admin account is removed |

## Indexes and why each exists

| Index | Query it serves |
|---|---|
| `ex_bookings_no_overlap` (GiST, room_id + range) | the constraint itself **and** `GET /rooms?free_from&free_to` + block conflict search (`&&` operator) |
| `ix_bookings_user_starts` (user_id, starts_at) | `GET /bookings/me`, per-user quota count |
| `ix_bookings_confirmed_starts` (starts_at) WHERE status='confirmed' | worker no-show scan. Partial: only the small set of still-confirmed rows is indexed |
| `ix_rooms_capacity` (capacity) WHERE is_active | `GET /rooms?min_capacity=` over active rooms |
| `ix_room_equipment_equipment` (equipment_id) | "rooms having equipment X". The PK (room_id, equipment_id) cannot serve lookups by equipment |
| `ix_booking_events_booking` (booking_id) | history of one booking; FK side index |
| `ix_notifications_user` (user_id, created_at) | `GET /notifications/me` newest first |
| `ix_notifications_pending` (created_at) WHERE status='pending' | worker outbox scan, stays tiny because sent rows leave the index |
| `ix_idempotency_created` (created_at) | hourly purge of keys older than 24 h |

## Migrations and seed on startup

`docker compose up` runs the one-shot `migrate` service: `alembic upgrade head && python -m app.seed`.
`backend` and `worker` depend on it with `condition: service_completed_successfully`, so the API
never starts against a half-migrated schema. Alembic records the applied revision in
`alembic_version`, so re-running is a no-op. The seed uses `ON CONFLICT DO NOTHING` / existence
checks, so it is also safe on every start (`tests/test_seed.py`).
