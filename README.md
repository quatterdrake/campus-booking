# Campus Room Booking

Distributed backend for booking university rooms (lecture halls, seminar rooms, library group-study
rooms, labs). CSS4004 Distributed Systems final project.

**Repository:** https://github.com/quatterdrake/campus-booking

**What it guarantees:** no double bookings even when many replicas race (PostgreSQL `EXCLUDE`
constraint), safe client retries (`Idempotency-Key`), a per-user quota that holds under parallel
requests, automatic release of no-shows, and graceful degradation when the cache or a replica dies.

```
client → nginx :8080 → backend ×2 (FastAPI, stateless JWT) → PostgreSQL 16 (source of truth)
                                   └─ Redis 7 (schedule cache, fail-open)
         worker (no-shows, notification outbox) ─┘   migrate (Alembic + seed, one-shot)
```

## Quick start (one command)

Requirements: Docker Desktop (or Docker Engine + Compose v2) and Git. Nothing else.

```bash
git clone https://github.com/quatterdrake/campus-booking.git
cd campus-booking
docker compose up --build
```

When `nginx` reports healthy, open **http://localhost:8080/docs** (Swagger UI).
Migrations and seed data run automatically: 3 buildings, 9 rooms, 5 equipment types, 2 accounts.

| Role | Email | Password |
|---|---|---|
| admin | `admin@campus.kz` | `Admin12345!` |
| user | `student@campus.kz` | `Student123!` |

Optional: `cp .env.example .env` to change passwords, the JWT secret, the replica count or the quota.

```bash
docker compose down        # stop
docker compose down -v     # stop and delete the database volume (fresh start)
BACKEND_REPLICAS=4 docker compose up -d    # scale the API
```

## 2-minute demo

In Swagger: `POST /auth/login` → copy `access_token` → **Authorize** → paste it.
Or with curl (Git Bash / WSL / macOS / Linux):

```bash
B=http://localhost:8080
T=$(curl -s -X POST $B/auth/login -H 'Content-Type: application/json' \
     -d '{"email":"student@campus.kz","password":"Student123!"}' | sed 's/.*"access_token":"\([^"]*\)".*/\1/')
D=$(date -u -d '+1 day' +%F)    # macOS: date -u -v+1d +%F

# 1. Load balancing: watch "instance" alternate between replicas
for i in 1 2 3 4; do curl -s $B/health; echo; done

# 2. Find a room with a projector for 30+ people that is free 10:00-11:00 tomorrow
curl -s "$B/rooms?equipment=projector&min_capacity=30&free_from=${D}T10:00:00%2B05:00&free_to=${D}T11:00:00%2B05:00" -H "Authorization: Bearer $T"

# 3. Book it. Run the SAME command twice: same booking id comes back (idempotent retry)
curl -s -X POST $B/bookings -H "Authorization: Bearer $T" -H "Idempotency-Key: demo-0001" \
  -H 'Content-Type: application/json' \
  -d "{\"room_id\":2,\"title\":\"Study group\",\"attendees\":12,\"starts_at\":\"${D}T10:00:00+05:00\",\"ends_at\":\"${D}T11:00:00+05:00\"}"

# 4. Schedule: first call "source":"db", second "source":"cache"
curl -s "$B/rooms/2/schedule?date=$D" -H "Authorization: Bearer $T"
```

Then run the fault-injection suite against the live stack (kills a replica, Redis, PostgreSQL):

```bash
bash scripts/fault_injection.sh            # log → reports/fault-injection-<UTC>.log
python scripts/bench.py --users 30 --duration 30 --label "docker compose on my laptop"
```

## API overview

Full contract: [`docs/openapi.json`](docs/openapi.json) (OpenAPI 3.1, 20 operations), live at `/docs`.

| Method | Path | Who | Purpose |
|---|---|---|---|
| POST | `/auth/register`, `/auth/login` | public | account, JWT |
| GET | `/auth/me` | user | profile |
| GET | `/buildings`, `/rooms`, `/rooms/{id}` | user | catalog and search (capacity, equipment, free window) |
| GET | `/rooms/{id}/schedule?date=` | user | busy intervals of a day (Redis-cached) |
| POST | `/bookings` | user | book. **Requires `Idempotency-Key`** |
| GET | `/bookings/me`, `/bookings/{id}` | user | my bookings |
| POST | `/bookings/{id}/cancel`, `/bookings/{id}/check-in` | owner (cancel: also admin) | state transitions |
| GET | `/notifications/me` | user | notification outbox |
| POST | `/admin/buildings`, `/admin/rooms` | admin | catalog |
| PATCH | `/admin/rooms/{id}` | admin | capacity, (de)activate |
| POST | `/admin/rooms/{id}/blocks` | admin | maintenance block (`force=true` cancels overlaps) |
| GET | `/admin/bookings`, `/admin/stats` | admin | all bookings, utilization, no-show rate |
| GET | `/health` | public | replica id, DB and cache status |

Business rules (configurable in `.env`): 08:00–22:00 Almaty time, 15-min slots, 30–180 min,
≤ 14 days ahead, ≤ 3 upcoming bookings per user, cancel ≥ 30 min before start,
check-in from −10 to +15 min, otherwise released as no-show.

## Tests

The tests use a real PostgreSQL (the real migration, constraint and locks), not SQLite.

**Easiest (only Docker needed, works the same on Windows, macOS and Linux):**

```bash
docker compose --profile test run --rm tests     # full suite + coverage, writes reports/test-report.txt
docker compose --profile test down               # remove the throwaway test database
```

It starts its own PostgreSQL (`test-db`, in memory) and never touches the main `db` volume.

**Or with a local Python:**

```bash
# start a throwaway PostgreSQL for tests
docker run -d --name campus-test-db -p 5433:5432 \
  -e POSTGRES_USER=campus -e POSTGRES_PASSWORD=campus -e POSTGRES_DB=campus_test postgres:16-alpine

cd backend
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
pytest                                           # coverage report included, fails under 85%
```

| Suite | What it proves |
|---|---|
| `test_rules.py` | unit tests of every business rule (pure functions, frozen clock) |
| `test_auth.py`, `test_rooms.py`, `test_bookings.py` | API integration: validation, RBAC, lifecycle, cache invalidation |
| `test_idempotency.py` | retry semantics, key reuse, failed requests do not burn keys |
| `test_concurrency.py` | real thread races: 25 users / 1 slot → 1 winner; quota under parallel requests; 10 parallel retries → 1 booking; block vs bookings; 2 workers never double-process |
| `test_faults.py` | Redis down → fail-open; PostgreSQL down → 503 + safe retry; stale cache cannot double-book |
| `test_worker.py`, `test_seed.py` | no-show release, outbox delivery with retries, key purge, worker survives DB outage |

Latest run: **94 passed, 99% coverage**. See [`reports/test-report.txt`](reports/test-report.txt).
CI (`.github/workflows/ci.yml`) runs the suite and a full `docker compose up` + fault-injection on every push.

## Results

| Measurement | Result | Source |
|---|---|---|
| Tests | 94 passed, coverage 99% | `reports/test-report.txt` |
| Fault injection (replica, Redis, PostgreSQL outages; 10-way race) | 16/16 checks passed | `reports/fault-injection-*.log` |
| Throughput, 30 users, 2 replicas | 619 req/s, p95 114 ms, 0 errors | `reports/benchmark-*.txt` |
| Same with Redis stopped | 325 req/s, p95 222 ms, 0 errors | `reports/benchmark-*.txt` |
| **Real `docker compose` on a Windows i3 laptop** | healthy from a clean clone; fault injection 16/16; 79 req/s, p95 603 ms, 0 errors | `reports/fault-injection-20261204T020344Z.log`, `reports/benchmark-20261204T020718Z.txt` |

Where these were measured is explained in [`reports/README.md`](reports/README.md).

## Documentation

| Document | Contents |
|---|---|
| [docs/requirements.md](docs/requirements.md) | problem, 15 functional + 10 measurable non-functional requirements, capacity estimation |
| [docs/HLD.md](docs/HLD.md) | architecture diagram, components, startup order, scaling path |
| [docs/LLD.md](docs/LLD.md) | class diagram, state machine, sequence diagrams, error model |
| [docs/erd.md](docs/erd.md) | ERD, 3NF reasoning, every constraint and index explained |
| [docs/cap-pacelc.md](docs/cap-pacelc.md) | CAP/PACELC position, locking, idempotency, the deadlock tests found |
| [docs/openapi.json](docs/openapi.json) | OpenAPI 3.1 (`cd backend && python export_openapi.py` regenerates it) |
| [CONTRIBUTING.md](CONTRIBUTING.md) | module ownership, branches, PR review rules |
| [AI_USE.md](AI_USE.md) | AI-use statement |

## Repository layout

```
backend/
  app/
    routers/     HTTP layer: auth, rooms, bookings, admin, misc (health, notifications)
    services/    rules.py (pure), bookings.py, catalog.py, jobs.py
    models.py  schemas.py  idempotency.py  cache.py  security.py  deps.py  worker.py  seed.py
  migrations/    Alembic (0001_initial: 9 tables, EXCLUDE constraint, indexes)
  tests/         94 tests
nginx/nginx.conf
scripts/         fault_injection.sh, bench.py, hooks
docs/            requirements, HLD, LLD, ERD, CAP/PACELC, OpenAPI, PNG diagrams
reports/         raw test, fault-injection and benchmark output
docker-compose.yml
```

## Team

| Module | Owner | Main files |
|---|---|---|
| 1. Auth, gateway and deployment | _member 1_ | `security.py`, `deps.py`, `routers/auth.py`, `nginx/`, `docker-compose.yml`, `Dockerfile` |
| 2. Catalog, search and cache | _member 2_ | `services/catalog.py`, `routers/rooms.py`, `cache.py`, catalog part of `routers/admin.py` |
| 3. Storage, concurrency and idempotency | _member 3_ | `models.py`, `migrations/`, `services/bookings.py`, `services/rules.py`, `idempotency.py`, `docs/erd.md`, `docs/cap-pacelc.md` |
| 4. Worker, notifications and QA | _member 4_ | `services/jobs.py`, `worker.py`, `routers/misc.py`, `tests/` infrastructure, `scripts/`, CI |
