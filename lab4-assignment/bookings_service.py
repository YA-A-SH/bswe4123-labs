"""Campus Room Booking Service (Lab Assignments 2 and 3), made observable for Lab 4.

Settings (environment variables, read when the service starts):
    ROOMS_DELAY         seconds to wait before every answer (default 0)
    ROOMS_FAILURE_RATE  chance (0 to 1) that a request is answered with a 500 error
                        before it is processed, to pretend to be unreliable (default 0)
    SEED_ROOMS          1 = start with four demo rooms, 0 = start empty (default 1)

Run:
    uvicorn bookings_service:app --port 8001
"""
import asyncio
import datetime
import os
import random
import re
import threading
from typing import Annotated

from fastapi import FastAPI, Path, Request, Response
from pydantic import BaseModel, model_validator

from observability import (ApiError, error_response, install, log_event, problem,
                           raise_if_problems)

OPEN_HOUR = 8    # rooms can be booked from 08:00 ...
CLOSE_HOUR = 20  # ... until 20:00

DELAY = float(os.getenv("ROOMS_DELAY", "0"))
FAILURE_RATE = float(os.getenv("ROOMS_FAILURE_RATE", "0"))

app = FastAPI(title="Campus Room Booking Service")


# Defined BEFORE install(): install() must add its middleware last, so that it is
# the outermost one and logs the answers of this one (including the injected 500).
@app.middleware("http")
async def slow_and_unreliable(request: Request, call_next):
    if request.url.path != "/health":
        if DELAY > 0:
            await asyncio.sleep(DELAY)  # await: does not block the other requests
        if FAILURE_RATE > 0 and random.random() < FAILURE_RATE:
            log_event("injected_failure", path=request.url.path)
            return error_response(500, "internal_error",
                                  "Injected failure (ROOMS_FAILURE_RATE)")
    return await call_next(request)


install(app, "rooms")

# ---------------------------------------------------------------------------
# Models. Every rule is checked and ALL the problems are reported together (422).
# ---------------------------------------------------------------------------
ROOM_ID = re.compile(r"^[A-Za-z0-9]{2,10}$")


class Room(BaseModel):
    id: str
    building: str
    capacity: int

    @model_validator(mode="after")
    def check_all(self):
        problems = []
        if not ROOM_ID.match(self.id):
            problems.append(problem("id", "must be 2 to 10 letters or digits, for example B205"))
        if not self.building.strip():
            problems.append(problem("building", "must not be empty"))
        if not 1 <= self.capacity <= 500:
            problems.append(problem("capacity", "must be between 1 and 500"))
        raise_if_problems(problems)
        return self


class BookingData(BaseModel):
    """What a client sends to book a room (the booking id is in the URI)."""
    room_id: str
    date: datetime.date
    start_hour: int
    end_hour: int
    purpose: str

    @model_validator(mode="after")
    def check_all(self):
        problems = []
        if not ROOM_ID.match(self.room_id):
            problems.append(problem("room_id", "must be 2 to 10 letters or digits, for example B205"))
        if self.date < datetime.date.today():
            problems.append(problem("date", "must not be in the past"))
        if not OPEN_HOUR <= self.start_hour <= CLOSE_HOUR - 1:
            problems.append(problem("start_hour", f"must be between {OPEN_HOUR} and {CLOSE_HOUR - 1}"))
        if not OPEN_HOUR + 1 <= self.end_hour <= CLOSE_HOUR:
            problems.append(problem("end_hour", f"must be between {OPEN_HOUR + 1} and {CLOSE_HOUR}"))
        if self.end_hour <= self.start_hour:
            problems.append(problem("end_hour", "must be greater than start_hour"))
        if not 3 <= len(self.purpose.strip()) <= 200:
            problems.append(problem("purpose", "must have 3 to 200 characters"))
        raise_if_problems(problems)
        return self


class Booking(BaseModel):
    """A stored booking (only used in answers, so it has no validation)."""
    id: str
    room_id: str
    date: datetime.date
    start_hour: int
    end_hour: int
    purpose: str


# The id of a booking is chosen by the client (this is what makes PUT retry-safe).
BookingId = Annotated[str, Path(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]

# ---------------------------------------------------------------------------
# Storage: in the memory of this process
# ---------------------------------------------------------------------------
rooms: dict[str, Room] = {}
bookings: dict[str, Booking] = {}
lock = threading.Lock()  # makes "check for overlap, then store" one atomic step

if os.getenv("SEED_ROOMS", "1") == "1":
    for _id, _building, _capacity in [("B101", "Science Building", 20),
                                      ("B205", "Science Building", 30),
                                      ("A110", "Main Building", 60),
                                      ("HALL1", "Main Building", 150)]:
        rooms[_id] = Room(id=_id, building=_building, capacity=_capacity)


def overlaps(start_a: int, end_a: int, start_b: int, end_b: int) -> bool:
    """True if [start_a, end_a) and [start_b, end_b) share some time (10-12 and 12-13 do not)."""
    return start_a < end_b and start_b < end_a


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/rooms", status_code=201)
def create_room(room: Room) -> Room:
    with lock:
        if room.id in rooms:
            raise ApiError(409, "conflict", f"Room {room.id} already exists")
        rooms[room.id] = room
    return room


@app.get("/rooms")
def list_rooms() -> list[Room]:
    return list(rooms.values())


@app.get("/rooms/{room_id}")
def get_room(room_id: str) -> Room:
    if room_id not in rooms:
        raise ApiError(404, "not_found", f"Room {room_id} not found")
    return rooms[room_id]


@app.put("/bookings/{booking_id}", status_code=201)
def create_booking(booking_id: BookingId, data: BookingData, response: Response) -> Booking:
    """Create a booking with a client-chosen id. Safe to retry.

    201 -> created.  200 -> the same id with the same data already exists (a retry).
    """
    with lock:
        if data.room_id not in rooms:
            raise ApiError(404, "not_found", f"Room {data.room_id} not found")

        existing = bookings.get(booking_id)
        if existing is not None:
            if existing.model_dump(exclude={"id"}) == data.model_dump():
                response.status_code = 200  # a retry: same request, same result
                return existing
            raise ApiError(409, "booking_id_in_use",
                           f"Booking id {booking_id} is already used by a different booking")

        # New id: the time slot must be free (a retried request never meets itself here).
        for other in bookings.values():
            if (other.room_id == data.room_id and other.date == data.date
                    and overlaps(data.start_hour, data.end_hour, other.start_hour, other.end_hour)):
                raise ApiError(409, "conflict",
                               f"Overlaps booking {other.id} "
                               f"({other.start_hour}:00-{other.end_hour}:00)")

        booking = Booking(id=booking_id, **data.model_dump())
        bookings[booking_id] = booking
    return booking


@app.get("/bookings")
def list_bookings(room_id: str | None = None, date: datetime.date | None = None) -> list[Booking]:
    """All bookings, optionally filtered by ?room_id=...&date=YYYY-MM-DD."""
    result = [b for b in bookings.values()
              if (room_id is None or b.room_id == room_id) and (date is None or b.date == date)]
    return sorted(result, key=lambda b: (b.date, b.room_id, b.start_hour))


@app.get("/bookings/{booking_id}")
def get_booking(booking_id: str) -> Booking:
    if booking_id not in bookings:
        raise ApiError(404, "not_found", f"Booking {booking_id} not found")
    return bookings[booking_id]


@app.delete("/bookings/{booking_id}", status_code=204)
def delete_booking(booking_id: str) -> Response:
    with lock:
        if booking_id not in bookings:
            raise ApiError(404, "not_found", f"Booking {booking_id} not found")
        del bookings[booking_id]
    return Response(status_code=204)
