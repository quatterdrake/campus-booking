"""Redis cache-aside for room schedules. Fail-open: if Redis is down, callers go to PostgreSQL.

Invalidation uses a per-room version counter instead of deleting keys:
    schedule key = schedule:{room_id}:v{version}:{date}
A write does INCR room_ver:{room_id}; every old key becomes unreachable at once and expires by TTL.
This avoids a race where a slow reader re-populates a key right after it was deleted.
"""
import json
import logging

import redis

from app.config import settings

log = logging.getLogger("app.cache")

_client: redis.Redis | None = None


def get_client() -> redis.Redis:
    global _client
    if _client is None:
        # Short timeouts: a dead Redis must cost milliseconds, not seconds, per request.
        _client = redis.Redis.from_url(
            settings.redis_url, socket_timeout=0.3, socket_connect_timeout=0.3, decode_responses=True
        )
    return _client


def _version(client: redis.Redis, room_id: int) -> str:
    return client.get(f"room_ver:{room_id}") or "0"


def get_schedule(room_id: int, day: str) -> dict | None:
    try:
        client = get_client()
        raw = client.get(f"schedule:{room_id}:v{_version(client, room_id)}:{day}")
        return json.loads(raw) if raw else None
    except redis.RedisError as exc:
        log.warning("cache read skipped (redis unavailable): %s", exc)
        return None


def put_schedule(room_id: int, day: str, value: dict) -> None:
    try:
        client = get_client()
        key = f"schedule:{room_id}:v{_version(client, room_id)}:{day}"
        client.set(key, json.dumps(value, default=str), ex=settings.schedule_cache_ttl_seconds)
    except redis.RedisError as exc:
        log.warning("cache write skipped (redis unavailable): %s", exc)


def invalidate_room(room_id: int) -> None:
    """Called after COMMIT. If Redis is down, stale entries live at most SCHEDULE_CACHE_TTL seconds;
    correctness is unaffected because every write is re-checked by the DB exclusion constraint."""
    try:
        get_client().incr(f"room_ver:{room_id}")
    except redis.RedisError as exc:
        log.warning("cache invalidation skipped (redis unavailable): %s", exc)


def ping() -> bool:
    try:
        return bool(get_client().ping())
    except redis.RedisError:
        return False
