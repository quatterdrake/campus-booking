from typing import Literal

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.db import get_session
from app.deps import CurrentUser, current_user, idempotency_key
from app.schemas import BookingIn, BookingOut
from app.services import bookings

router = APIRouter(prefix="/bookings", tags=["Bookings"])

Status = Literal["confirmed", "checked_in", "cancelled", "no_show"]

ERRORS = {
    401: {"description": "Missing or invalid token"},
    404: {"description": "Room or booking not found"},
    409: {"description": "SLOT_TAKEN, QUOTA_EXCEEDED, ROOM_INACTIVE, CANCEL_DEADLINE_PASSED, ..."},
    422: {"description": "Validation error or business rule (OUTSIDE_HOURS, TOO_LONG, ...)"},
    503: {"description": "Database unavailable (CP: refuse rather than risk a double booking)"},
}


@router.post("", response_model=BookingOut, status_code=201, responses=ERRORS, summary="Book a room (idempotent)")
def create(data: BookingIn, key: str = Depends(idempotency_key), user: CurrentUser = Depends(current_user)):
    status, body = bookings.create_booking(user, data, key)
    return JSONResponse(status_code=status, content=body)


@router.get("/me", response_model=list[BookingOut], summary="My bookings")
def mine(
    status: Status | None = None,
    upcoming: bool = False,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: CurrentUser = Depends(current_user),
    session: Session = Depends(get_session),
):
    return bookings.list_user_bookings(session, user, status, upcoming, limit, offset)


@router.get("/{booking_id}", response_model=BookingOut, responses=ERRORS, summary="Booking details (owner or admin)")
def get_one(booking_id: int = Path(gt=0), user: CurrentUser = Depends(current_user), session: Session = Depends(get_session)):
    return bookings.get_booking(session, user, booking_id)


@router.post("/{booking_id}/cancel", response_model=BookingOut, responses=ERRORS,
             summary="Cancel (owner up to the deadline, admin any time). Repeating is safe.")
def cancel(booking_id: int = Path(gt=0), user: CurrentUser = Depends(current_user)):
    return bookings.cancel_booking(user, booking_id)


@router.post("/{booking_id}/check-in", response_model=BookingOut, responses=ERRORS,
             summary="Check in (owner, from 10 min before to 15 min after the start)")
def check_in(booking_id: int = Path(gt=0), user: CurrentUser = Depends(current_user)):
    return bookings.check_in(user, booking_id)
