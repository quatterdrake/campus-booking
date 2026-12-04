"""Runtime settings, read once from environment variables."""
import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


@dataclass
class Settings:
    database_url: str = field(
        default_factory=lambda: os.getenv(
            "DATABASE_URL",
            "postgresql+psycopg://campus:campus@localhost:5432/campus",
        )
    )
    redis_url: str = field(default_factory=lambda: os.getenv("REDIS_URL", "redis://localhost:6379/0"))
    jwt_secret: str = field(default_factory=lambda: os.getenv("JWT_SECRET", "dev-only-secret-change-me"))
    jwt_ttl_minutes: int = field(default_factory=lambda: _int("JWT_TTL_MINUTES", 60))

    # Campus rules (all configurable, defaults are documented in docs/requirements.md)
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo(os.getenv("CAMPUS_TZ", "Asia/Almaty")))
    open_hour: int = field(default_factory=lambda: _int("OPEN_HOUR", 8))
    close_hour: int = field(default_factory=lambda: _int("CLOSE_HOUR", 22))
    slot_minutes: int = field(default_factory=lambda: _int("SLOT_MINUTES", 15))
    min_duration_minutes: int = field(default_factory=lambda: _int("MIN_DURATION_MINUTES", 30))
    max_duration_minutes: int = field(default_factory=lambda: _int("MAX_DURATION_MINUTES", 180))
    max_days_ahead: int = field(default_factory=lambda: _int("MAX_DAYS_AHEAD", 14))
    max_active_bookings: int = field(default_factory=lambda: _int("MAX_ACTIVE_BOOKINGS", 3))
    cancel_deadline_minutes: int = field(default_factory=lambda: _int("CANCEL_DEADLINE_MINUTES", 30))
    checkin_early_minutes: int = field(default_factory=lambda: _int("CHECKIN_EARLY_MINUTES", 10))
    checkin_grace_minutes: int = field(default_factory=lambda: _int("CHECKIN_GRACE_MINUTES", 15))

    schedule_cache_ttl_seconds: int = field(default_factory=lambda: _int("SCHEDULE_CACHE_TTL", 30))
    idempotency_ttl_hours: int = field(default_factory=lambda: _int("IDEMPOTENCY_TTL_HOURS", 24))


settings = Settings()
