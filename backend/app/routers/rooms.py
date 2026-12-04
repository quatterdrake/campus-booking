from datetime import date

from fastapi import APIRouter, Depends, Path, Query
from pydantic import AwareDatetime
from sqlalchemy.orm import Session

from app.db import get_session
from app.deps import CurrentUser, current_user
from app.schemas import BuildingOut, RoomOut, ScheduleOut
from app.services import catalog

router = APIRouter(tags=["Rooms"])


@router.get("/buildings", response_model=list[BuildingOut], summary="List buildings")
def list_buildings(_: CurrentUser = Depends(current_user), session: Session = Depends(get_session)):
    return catalog.list_buildings(session)


@router.get("/rooms", response_model=list[RoomOut], summary="Search rooms (filters combine with AND)")
def search_rooms(
    building_id: int | None = Query(None, gt=0),
    min_capacity: int | None = Query(None, ge=1, le=1000),
    equipment: list[str] = Query(default=[], max_length=10, description="e.g. ?equipment=projector&equipment=pc"),
    free_from: AwareDatetime | None = Query(None, description="Only rooms free for the whole period"),
    free_to: AwareDatetime | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: CurrentUser = Depends(current_user),
    session: Session = Depends(get_session),
):
    return catalog.search_rooms(session, building_id, min_capacity, equipment, free_from, free_to, limit, offset)


@router.get("/rooms/{room_id}", response_model=RoomOut, summary="Room details")
def get_room(room_id: int = Path(gt=0), _: CurrentUser = Depends(current_user), session: Session = Depends(get_session)):
    return catalog.get_room(session, room_id)


@router.get("/rooms/{room_id}/schedule", response_model=ScheduleOut, summary="Busy intervals for one day (cached)")
def schedule(
    room_id: int = Path(gt=0),
    day: date | None = Query(None, alias="date", description="YYYY-MM-DD, campus time; default today"),
    _: CurrentUser = Depends(current_user),
    session: Session = Depends(get_session),
):
    return catalog.room_schedule(session, room_id, day or catalog.today_local())
