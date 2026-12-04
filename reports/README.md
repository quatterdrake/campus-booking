# Reports

All files here are raw output of real runs. Nothing is edited by hand.

| File | Produced by | Environment |
|---|---|---|
| `test-report.txt` | `cd backend && pytest -v` | Python 3.13, PostgreSQL 16 (real DB, real migrations), fakeredis |
| `fault-injection-*.log` | `scripts/fault_injection.sh` | see the `hooks=` line in each log header |
| `benchmark-*.txt` | `scripts/bench.py` | see the `# environment:` line in each report |

The first fault-injection log and both benchmarks were produced in the development container,
which has no Docker Hub access. It ran the same topology as `docker-compose.yml` as plain processes:
nginx 1.24 in front of 2 uvicorn replicas, PostgreSQL 16, Redis 7 and the worker, with failures
injected by `scripts/hooks-local-dev.sh`.

The real Docker stack was then run on a Windows 10 laptop (Intel i3-6006U, 2 cores / 4 threads, 8 GB RAM,
5400 rpm HDD, Docker Desktop on WSL2) from a clean clone: `fault-injection-20261204T020344Z.log`
(16/16 checks, `hooks=hooks-compose.sh`) and `benchmark-20261204T020718Z.txt`.

To reproduce on your machine:

```bash
docker compose up -d --build        # wait until http://localhost:8080/health answers
bash scripts/fault_injection.sh                       # writes reports/fault-injection-<UTC>.log
python scripts/bench.py --users 30 --duration 30 --label "docker compose on <your machine>"
```

CI (`.github/workflows/ci.yml`) also runs `fault_injection.sh` against the real containers on every push
and uploads the log as a build artifact.

## Benchmark findings (dev container, 30 virtual users, 30 s)

| Setup | Throughput | p50 | p95 | 5xx |
|---|---|---|---|---|
| Redis on (schedule served from cache) | 618.8 req/s | 43.5 ms | 114.0 ms | 0 |
| Redis stopped (every read hits PostgreSQL) | 325.3 req/s | 78.2 ms | 221.9 ms | 0 |
| **docker compose on the i3 laptop**, 20 users | 79.4 req/s | 214.3 ms | 602.7 ms | 0 |

- The Redis cache roughly doubles throughput on the read-heavy mix (70% schedule reads).
- With Redis down the service keeps working (fail-open), just slower: this is the cost of
  the AP-side degradation documented in `docs/cap-pacelc.md`.
- Most `409`s on `POST /bookings` are expected: each virtual user hits the 3-booking quota
  (`QUOTA_EXCEEDED`) or a slot someone already took (`SLOT_TAKEN`). Zero 5xx under contention.
- The bottleneck is CPU: 2 vCPUs shared by nginx, both replicas, PostgreSQL and the load generator.
- On the i3 laptop the same mix reaches 79 req/s with p95 603 ms. That misses the NFR-02 target
  (p95 < 300 ms), still with 0 errors: six containers, the WSL2 VM and the load generator share
  2 physical cores and a 5400 rpm disk. It is a hardware limit of the demo laptop, not a correctness problem.
