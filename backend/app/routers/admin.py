from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.db import get_session
from app.deps import CurrentUser, idempotency_key, require_admin
from app.schemas import BlockIn, BlockOut, BookingOut, BuildingIn, BuildingOut, RoomIn, RoomOut, RoomPatch, StatsOut
from app.services import bookings, catalog

router = APIRouter(prefix="/admin", tags=["Admin"], responses={403: {"description": "Admin role required"}})


@router.post("/buildings", response_model=BuildingOut, status_code=201, summary="Create a building")
def create_building(data: BuildingIn, _: CurrentUser = Depends(require_admin)):
    return catalog.create_building(data)


@router.post("/rooms", response_model=RoomOut, status_code=201, summary="Create a room with equipment")
def create_room(data: RoomIn, _: CurrentUser = Depends(require_admin)):
    return catalog.create_room(data)


@router.patch("/rooms/{room_id}", response_model=RoomOut, summary="Change capacity or (de)activate a room")
def patch_room(patch: RoomPatch, room_id: int = Path(gt=0), _: CurrentUser = Depends(require_admin)):
    return catalog.update_room(room_id, patch)


@router.post("/rooms/{room_id}/blocks", response_model=BlockOut, status_code=201,
             summary="Block a room for maintenance (idempotent; force=true cancels overlapping bookings)")
def block_room(data: BlockIn, room_id: int = Path(gt=0), key: str = Depends(idempotency_key),
               admin: CurrentUser = Depends(require_admin)):
    status, body = bookings.create_block(admin, room_id, data, key)
    return JSONResponse(status_code=status, content=body)


@router.get("/bookings", response_model=list[BookingOut], summary="All bookings with filters")
def all_bookings(
    room_id: int | None = Query(None, gt=0),
    status: Literal["confirmed", "checked_in", "cancelled", "no_show"] | None = None,
    day: date | None = Query(None, alias="date"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: CurrentUser = Depends(require_admin),
    session: Session = Depends(get_session),
):
    return bookings.list_all_bookings(session, room_id, status, day, limit, offset)


@router.get("/stats", response_model=StatsOut, summary="Utilization and no-show rate for a day")
def stats(day: date | None = Query(None, alias="date"), _: CurrentUser = Depends(require_admin),
          session: Session = Depends(get_session)):
    return bookings.stats_for_day(session, day or catalog.today_local())
