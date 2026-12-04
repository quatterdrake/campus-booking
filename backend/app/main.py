import logging

from fastapi import FastAPI, Request

from app.errors import install_handlers
from app.routers import admin, auth, bookings, misc, rooms

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

app = FastAPI(
    title="Campus Room Booking API",
    version="1.0.0",
    description=(
        "Distributed backend for booking university rooms. "
        "Mutating booking endpoints require an `Idempotency-Key` header. "
        "Times are ISO-8601 with an offset; campus rules use Asia/Almaty time."
    ),
)
install_handlers(app)

app.include_router(misc.router)
app.include_router(auth.router)
app.include_router(rooms.router)
app.include_router(bookings.router)
app.include_router(admin.router)


@app.middleware("http")
async def instance_header(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Instance"] = misc.INSTANCE  # visible load balancing in the demo
    return response
