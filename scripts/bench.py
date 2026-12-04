#!/usr/bin/env python3
"""Closed-loop load test, standard library only.

    python scripts/bench.py --base http://localhost:8080 --users 30 --duration 30 --label "docker compose, laptop"

Each virtual user loops: 70% GET schedule (cache path), 20% GET /rooms search (DB path),
10% POST /bookings with a random slot (write path: many 409 SLOT_TAKEN by design).
Prints and saves reports/benchmark-<UTC>.txt with RPS, latency percentiles and status counts.
"""
import argparse
import json
import os
import random
import statistics
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone


def call(base, method, path, token=None, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        payload, status = exc.read(), exc.code
    except Exception:
        payload, status = b"", 0  # connection error / timeout
    return status, (time.perf_counter() - start) * 1000, payload


def percentile(values, p):
    if not values:
        return 0.0
    values = sorted(values)
    k = (len(values) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8080")
    ap.add_argument("--users", type=int, default=30)
    ap.add_argument("--duration", type=int, default=30)
    ap.add_argument("--label", default="unspecified environment")
    args = ap.parse_args()

    run = uuid.uuid4().hex[:6]
    print(f"registering {args.users} users ...")
    tokens = []
    for i in range(args.users):
        email = f"bench-{run}-{i}@test.kz"
        call(args.base, "POST", "/auth/register", body={"email": email, "password": "Passw0rd1", "full_name": f"Bench {i}"})
        _, _, raw = call(args.base, "POST", "/auth/login", body={"email": email, "password": "Passw0rd1"})
        tokens.append(json.loads(raw)["access_token"])

    _, _, raw = call(args.base, "GET", "/rooms?limit=200", tokens[0])
    rooms = [r["id"] for r in json.loads(raw)]
    days = [(datetime.now(timezone.utc) + timedelta(days=d)).date().isoformat() for d in range(2, 6)]

    latencies = defaultdict(list)
    statuses = defaultdict(Counter)
    lock = threading.Lock()
    deadline = time.monotonic() + args.duration

    def vu(token):
        rng = random.Random()
        while time.monotonic() < deadline:
            roll = rng.random()
            if roll < 0.7:
                name = "GET /rooms/{id}/schedule"
                st, ms, _ = call(args.base, "GET", f"/rooms/{rng.choice(rooms)}/schedule?date={rng.choice(days)}", token)
            elif roll < 0.9:
                name = "GET /rooms?filters"
                st, ms, _ = call(args.base, "GET", f"/rooms?min_capacity={rng.choice([5, 20, 40])}", token)
            else:
                name = "POST /bookings"
                hour = rng.randint(8, 20)
                day = rng.choice(days)
                body = {"room_id": rng.choice(rooms), "title": "Bench", "attendees": 2,
                        "starts_at": f"{day}T{hour:02d}:00:00+05:00", "ends_at": f"{day}T{hour:02d}:30:00+05:00"}
                st, ms, _ = call(args.base, "POST", "/bookings", token, body, {"Idempotency-Key": uuid.uuid4().hex})
            with lock:
                latencies[name].append(ms)
                statuses[name][st] += 1

    print(f"running {args.users} virtual users for {args.duration}s against {args.base} ...")
    started = time.monotonic()
    threads = [threading.Thread(target=vu, args=(t,)) for t in tokens]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.monotonic() - started

    total = sum(len(v) for v in latencies.values())
    errors = sum(c for s in statuses.values() for code, c in s.items() if code == 0 or code >= 500)
    lines = [
        f"# Benchmark {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"# environment: {args.label}",
        f"# target={args.base} users={args.users} duration={args.duration}s",
        "",
        f"total requests : {total}",
        f"throughput     : {total / elapsed:.1f} req/s",
        f"5xx / network  : {errors} ({100 * errors / max(total, 1):.2f}%)",
        "",
        f"{'endpoint':28} {'count':>7} {'p50 ms':>8} {'p95 ms':>8} {'p99 ms':>8} {'mean':>8}  statuses",
    ]
    all_ms = []
    for name in sorted(latencies):
        ms = latencies[name]
        all_ms += ms
        codes = ", ".join(f"{k}:{v}" for k, v in sorted(statuses[name].items()))
        lines.append(f"{name:28} {len(ms):7d} {percentile(ms, 50):8.1f} {percentile(ms, 95):8.1f} "
                     f"{percentile(ms, 99):8.1f} {statistics.mean(ms):8.1f}  {codes}")
    lines.append(f"{'ALL':28} {len(all_ms):7d} {percentile(all_ms, 50):8.1f} {percentile(all_ms, 95):8.1f} "
                 f"{percentile(all_ms, 99):8.1f} {statistics.mean(all_ms):8.1f}")
    report = "\n".join(lines)
    print(report)

    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "reports")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"benchmark-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.txt")
    with open(path, "w") as f:
        f.write(report + "\n")
    print(f"saved {path}")


if __name__ == "__main__":
    main()
