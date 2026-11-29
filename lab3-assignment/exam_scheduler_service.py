
import datetime
import logging
import os
import time
from typing import Annotated

import httpx
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field, StringConstraints, model_validator

ROOMS_URL = os.getenv("ROOMS_URL", "http://localhost:8001")
TIMEOUT = float(os.getenv("ROOMS_TIMEOUT", "2.0"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))
BACKOFF_BASE = float(os.getenv("BACKOFF_BASE", "0.5"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger("scheduler")

app = FastAPI(title="Exam Scheduler Service")
rooms_api = httpx.Client(base_url=ROOMS_URL, timeout=TIMEOUT)

class ExamRequest(BaseModel):
    exam_id: Annotated[str, StringConstraints(min_length=3, max_length=50,
                                              pattern=r"^[A-Za-z0-9_-]+$")]
    course_code: str = Field(min_length=3, max_length=20, examples=["BSWE4321"])
    date: datetime.date
    start_hour: int = Field(ge=8, le=19)
    end_hour: int = Field(ge=9, le=20)
    students: int = Field(ge=1, examples=[45])

    @model_validator(mode="after")
    def end_after_start(self):
        if self.end_hour <= self.start_hour:
            raise ValueError("end_hour must be greater than start_hour")
        return self

def call_rooms(method: str, path: str, **kwargs) -> httpx.Response:
   
    reason = "unknown"
    for attempt in range(MAX_RETRIES + 1):
        try:
            reply = rooms_api.request(method, path, **kwargs)
            if reply.status_code < 500:
                return reply
            reason = f"status {reply.status_code}"
        except httpx.TimeoutException:
            reason = "timeout"
        except httpx.TransportError as error:  # connection refused, reset, ...
            reason = f"connection error ({type(error).__name__})"

        if attempt == MAX_RETRIES:
            break
        wait = BACKOFF_BASE * 2 ** attempt
        log.warning("%s %s failed: %s. Retry %d of %d in %.1f s",
                    method, path, reason, attempt + 1, MAX_RETRIES, wait)
        time.sleep(wait)

    log.error("%s %s failed: %s. Giving up after %d attempts",
              method, path, reason, MAX_RETRIES + 1)
    raise HTTPException(
        status_code=503,
        detail=f"Room Booking Service unavailable ({reason}) after {MAX_RETRIES + 1} attempts")


def overlaps(start_a: int, end_a: int, start_b: int, end_b: int) -> bool:
    return start_a < end_b and start_b < end_a


def result(exam: ExamRequest, booking_id: str, room_id: str, capacity: int | None) -> dict:
    return {"exam_id": exam.exam_id, "booking_id": booking_id, "room_id": room_id,
            "room_capacity": capacity, "course_code": exam.course_code,
            "date": str(exam.date), "start_hour": exam.start_hour,
            "end_hour": exam.end_hour, "students": exam.students}

@app.get("/config")
def config() -> dict:
    return {"rooms_url": ROOMS_URL, "timeout_seconds": TIMEOUT,
            "max_retries": MAX_RETRIES, "backoff_base_seconds": BACKOFF_BASE}


@app.post("/exams", status_code=201)
def schedule_exam(exam: ExamRequest, response: Response) -> dict:
    booking_id = f"exam-{exam.exam_id}"
    purpose = f"Exam {exam.course_code}"

      reply = call_rooms("GET", f"/bookings/{booking_id}")
    if reply.status_code == 200:
        old = reply.json()
        same = (old["date"] == str(exam.date) and old["start_hour"] == exam.start_hour
                and old["end_hour"] == exam.end_hour and old["purpose"] == purpose)
        if not same:
            raise HTTPException(409, f"Exam id {exam.exam_id} is already used for another exam")
        response.status_code = 200
        return result(exam, booking_id, old["room_id"], None)

      reply = call_rooms("GET", "/rooms")
    candidates = sorted((r for r in reply.json() if r["capacity"] >= exam.students),
                        key=lambda r: (r["capacity"], r["id"]))
    if not candidates:
        raise HTTPException(409, f"No room has room for {exam.students} students")
    reply = call_rooms("GET", "/bookings", params={"date": str(exam.date)})
    busy = {b["room_id"] for b in reply.json()
            if overlaps(exam.start_hour, exam.end_hour, b["start_hour"], b["end_hour"])}
   body = {"date": str(exam.date), "start_hour": exam.start_hour,
            "end_hour": exam.end_hour, "purpose": purpose}
    for room in candidates:
        if room["id"] in busy:
            continue
        reply = call_rooms("PUT", f"/bookings/{booking_id}",
                           json={"room_id": room["id"], **body})
        if reply.status_code in (200, 201):
            return result(exam, booking_id, room["id"], room["capacity"])
        log.info("Room %s refused the booking (%s), trying the next room",
                 room["id"], reply.status_code)

    raise HTTPException(409, "No free room is large enough at that time")
