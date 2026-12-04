import os
import socket

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import cache
from app.db import engine, get_session
from app.deps import CurrentUser, current_user
from app.models import Notification
from app.schemas import NotificationOut

router = APIRouter()
# In Docker the hostname is the container ID, unique per replica.
INSTANCE = os.getenv("INSTANCE_NAME", socket.gethostname())


@router.get("/health", tags=["Health"], summary="Liveness + dependency status; shows which replica answered")
def health():
    db_ok = True
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError:
        db_ok = False
    body = {
        "status": "ok" if db_ok else "degraded",
        "instance": INSTANCE,
        "database": "up" if db_ok else "down",
        "cache": "up" if cache.ping() else "down (fail-open: reads go to PostgreSQL)",
    }
    # Redis down is not fatal (AP side); PostgreSQL down is (CP side) → 503 takes the replica out of rotation.
    return JSONResponse(status_code=200 if db_ok else 503, content=body)


@router.get("/notifications/me", response_model=list[NotificationOut], tags=["Notifications"],
            summary="My notifications (outbox, newest first)")
def my_notifications(
    limit: int = Query(50, ge=1, le=200),
    user: CurrentUser = Depends(current_user),
    session: Session = Depends(get_session),
):
    return session.scalars(
        select(Notification).where(Notification.user_id == user.id).order_by(Notification.id.desc()).limit(limit)
    ).all()
