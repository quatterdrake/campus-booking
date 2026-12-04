"""Request/response models. `extra="forbid"` rejects unknown fields (strict input validation)."""
import re
from datetime import date, datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, EmailStr, Field, field_validator

STRICT = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ---------- auth ----------

class RegisterIn(BaseModel):
    model_config = STRICT
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)  # bcrypt uses only the first 72 bytes
    full_name: str = Field(min_length=2, max_length=120)

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        if not re.search(r"[A-Za-z]", v) or not re.search(r"\d", v):
            raise ValueError("password must contain at least one letter and one digit")
        return v


class LoginIn(BaseModel):
    model_config = STRICT
    email: EmailStr
    password: str = Field(min_length=1, max_length=72)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    email: str
    full_name: str
    role: str


# ---------- catalog ----------

class BuildingIn(BaseModel):
    model_config = STRICT
    code: str = Field(min_length=1, max_length=10, pattern=r"^[A-Z0-9-]+$")
    name: str = Field(min_length=2, max_length=120)
    address: str | None = Field(default=None, max_length=200)


class BuildingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    name: str
    address: str | None


class EquipmentItem(BaseModel):
    model_config = STRICT
    code: str = Field(min_length=1, max_length=30, pattern=r"^[a-z0-9_]+$")
    quantity: int = Field(default=1, ge=1, le=500)


class RoomIn(BaseModel):
    model_config = STRICT
    building_id: int = Field(gt=0)
    number: str = Field(min_length=1, max_length=20)
    capacity: int = Field(ge=1, le=1000)
    equipment: list[EquipmentItem] = Field(default_factory=list, max_length=20)


class RoomPatch(BaseModel):
    model_config = STRICT
    capacity: int | None = Field(default=None, ge=1, le=1000)
    is_active: bool | None = None


class RoomOut(BaseModel):
    id: int
    building_id: int
    building_code: str
    number: str
    capacity: int
    is_active: bool
    equipment: dict[str, int]


class ScheduleSlot(BaseModel):
    booking_id: int
    starts_at: datetime
    ends_at: datetime
    status: str
    kind: str


class ScheduleOut(BaseModel):
    room_id: int
    date: date
    timezone: str
    open_from: datetime
    open_until: datetime
    busy: list[ScheduleSlot]
    source: str  # "cache" or "db" — makes cache behavior visible in the demo


# ---------- bookings ----------

class BookingIn(BaseModel):
    model_config = STRICT
    room_id: int = Field(gt=0)
    title: str = Field(min_length=3, max_length=120)
    attendees: int = Field(ge=1, le=1000)
    starts_at: AwareDatetime
    ends_at: AwareDatetime


class BlockIn(BaseModel):
    model_config = STRICT
    title: str = Field(min_length=3, max_length=120)
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    force: bool = False  # cancel overlapping user bookings and notify their owners


class BookingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    room_id: int
    user_id: int
    kind: str
    title: str
    attendees: int
    starts_at: datetime
    ends_at: datetime
    status: str
    checked_in_at: datetime | None
    cancelled_at: datetime | None
    created_at: datetime


class BlockOut(BaseModel):
    block: BookingOut
    cancelled_booking_ids: list[int]


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    booking_id: int | None
    type: str
    message: str
    status: str
    created_at: datetime
    sent_at: datetime | None


class StatsOut(BaseModel):
    date: date
    bookings_by_status: dict[str, int]
    booked_hours: float
    open_hours_capacity: float
    utilization_percent: float
    no_show_rate_percent: float
