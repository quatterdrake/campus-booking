# High-Level Design

Rendered: [`hld.png`](hld.png).

```mermaid
flowchart LR
    C["Clients<br/>Swagger UI, mobile, web"] -->|"HTTP :8080"| N["nginx<br/>load balancer<br/>round-robin, retry GET on failure"]

    subgraph net["Docker network: backend-net (internal)"]
        N --> B1["backend replica 1<br/>FastAPI + uvicorn<br/>stateless, JWT"]
        N --> B2["backend replica 2<br/>FastAPI + uvicorn<br/>stateless, JWT"]

        B1 -->|"SQL, all writes<br/>EXCLUDE constraint, row locks"| PG[("PostgreSQL 16<br/>source of truth<br/>volume pgdata")]
        B2 --> PG
        B1 -.->|"cache-aside, fail-open<br/>TTL 30 s"| R[("Redis 7<br/>schedule cache<br/>no persistence")]
        B2 -.-> R

        W["worker<br/>no-show release<br/>outbox delivery<br/>key purge"] -->|"SKIP LOCKED batches"| PG
        W -.->|"invalidate"| R

        M["migrate (one-shot)<br/>alembic upgrade head<br/>+ seed"] --> PG
    end

    W -.->|"notify (stub)"| E["E-mail / SMS provider"]
```

## Components

| Component | Image | Replicas | Responsibility | State |
|---|---|---|---|---|
| nginx | `nginx:1.28-alpine` | 1 | Single entry point on :8080, round-robin across replicas (re-resolved via Docker DNS every 5 s), retries GETs on a dead replica | none |
| backend | built from `backend/Dockerfile` | 2 (`BACKEND_REPLICAS`) | REST API, validation, JWT auth + RBAC, business rules, transactions | **none** (stateless) |
| worker | same image, `python -m app.worker` | 1 (safe to scale) | No-show release, notification delivery (outbox), idempotency-key purge | none |
| migrate | same image | one-shot | Alembic migrations + idempotent seed, then exits 0 | none |
| PostgreSQL | `postgres:16-alpine` | 1 primary | Bookings, catalog, users, audit, outbox, idempotency keys | volume `pgdata` |
| Redis | `redis:7-alpine` | 1 | Schedule cache (64 MB, LRU, no persistence) | disposable |

Only nginx publishes a port. PostgreSQL and Redis are reachable only inside `backend-net`.

## Startup order (one command)

```mermaid
flowchart LR
    db["db<br/>healthy: pg_isready"] --> migrate["migrate<br/>completed successfully"]
    migrate --> backend["backend x2<br/>healthy: GET /health"]
    migrate --> worker
    redis["redis<br/>started"] --> backend
    backend --> nginx["nginx<br/>healthy"]
```

`docker compose up --build` boots everything in this order. Redis is only a `service_started`
dependency because the API works without it.

## Main request flow: booking a room

1. Client → nginx → one replica: `POST /bookings` with `Authorization: Bearer <JWT>` and `Idempotency-Key`.
2. Replica verifies the JWT locally (no session store) and validates the body (pydantic, `extra="forbid"`).
3. One PostgreSQL transaction: claim idempotency key → validate rules → lock room (share) → lock user
   (quota) → INSERT booking (EXCLUDE constraint) → audit event → outbox notification → store response → COMMIT.
4. After COMMIT: `INCR room_ver:{room}` in Redis (cache invalidation, best-effort).
5. Worker later delivers the notification and, if nobody checks in, releases the slot as `no_show`.

Detailed sequences: [`LLD.md`](LLD.md). Trade-offs: [`cap-pacelc.md`](cap-pacelc.md).

## Scaling path

- **More API throughput:** `BACKEND_REPLICAS=4 docker compose up -d`. nginx picks the new replicas up
  through DNS re-resolution, with no config change.
- **More read throughput:** schedule reads already come from Redis. The next step would be a
  PostgreSQL read replica for search, and only for search, because writes and the availability
  filter must stay on the primary (CP).
- **Workers:** safe to run N copies (`FOR UPDATE SKIP LOCKED`).
- **Limit:** a single PostgreSQL primary. At campus scale (~50 writes/s peak, see
  `requirements.md`) this is far from saturation.
