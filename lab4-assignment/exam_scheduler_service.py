"""Exam Scheduler Service (Lab Assignments 3 and 4).

Books a room for an exam by calling the Room Booking Service.

Settings (environment variables, read when the service starts):
    ROOMS_URL      address of the Room Booking Service   (default http://127.0.0.1:8001)
    ROOMS_TIMEOUT  seconds to wait for one answer        (default 2.0)
    MAX_RETRIES    how many times a failed call is retried (default 3)
    BACKOFF_BASE   first wait between retries, doubled each time (default 0.5)

Run:
    uvicorn exam_scheduler_service:app --port 8002
"""
import datetime
import os
import re
import time

import httpx
from fastapi import FastAPI, Response
from pydantic import BaseModel, model_validator

from observability import (ApiError, current_request_id, install, log_event, problem,
                           raise_if_problems)

ROOMS_URL = os.getenv("ROOMS_URL", "http://127.0.0.1:8001")
TIMEOUT = float(os.getenv("ROOMS_TIMEOUT", "2.0"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))
BACKOFF_BASE = float(os.getenv("BACKOFF_BASE", "0.5"))

app = FastAPI(title="Exam Scheduler Service")
install(app, "scheduler")
rooms_api = httpx.Client(base_url=ROOMS_URL, timeout=TIMEOUT)


# ---------------------------------------------------------------------------
# Request model. Every rule is checked and ALL the problems are reported together.
# ---------------------------------------------------------------------------
EXAM_ID = re.compile(r"^EX-[0-9]{3,6}$")          # for example EX-0042
COURSE_CODE = re.compile(r"^[A-Z]{4}[0-9]{4}$")   # for example BSWE4321


class ExamRequest(BaseModel):
    exam_id: str
    course_code: str
    date: datetime.date
    start_hour: int
    end_hour: int
    students: int

    @model_validator(mode="after")
    def check_all(self):
        problems = []
        if not EXAM_ID.match(self.exam_id):
            problems.append(problem("exam_id", "must look like EX-0042 (EX- and 3 to 6 digits)"))
        if not COURSE_CODE.match(self.course_code):
            problems.append(problem("course_code", "must look like BSWE4321 (4 capital letters, 4 digits)"))
        if self.date < datetime.date.today():
            problems.append(problem("date", "must not be in the past"))
        if not 8 <= self.start_hour <= 19:
            problems.append(problem("start_hour", "must be between 8 and 19"))
        if not 9 <= self.end_hour <= 20:
            problems.append(problem("end_hour", "must be between 9 and 20"))
        if self.end_hour <= self.start_hour:
            problems.append(problem("end_hour", "must be after start_hour"))
        if not 1 <= self.students <= 500:
            problems.append(problem("students", "must be between 1 and 500"))
        raise_if_problems(problems)
        return self


# ---------------------------------------------------------------------------
# Calling the Room Booking Service (same request id on every call and every retry)
# ---------------------------------------------------------------------------
# failure kind -> (status code of the scheduler, error code, message)
FAILURES = {
    "error_answer": (502, "bad_gateway",
                     "The Room Booking Service answered with an error, even after all the retries"),
    "unreachable": (503, "service_unavailable",
                    "The Room Booking Service cannot be reached"),
    "too_slow": (504, "gateway_timeout",
                 "The Room Booking Service is too slow, even after all the retries"),
}


def call_rooms(method: str, path: str, **kwargs) -> httpx.Response:
    """Call the Room Booking Service and retry what can be temporary.

    Retried: a 5xx answer, a timeout, a connection error.
    Not retried: every other answer (404, 409 ... are real answers).
    The wait before retry n is BACKOFF_BASE * 2^(n-1). If every attempt fails we raise
    502 (it answered with an error), 504 (too slow) or 503 (cannot be reached).
    """
    headers = {"X-Request-ID": current_request_id()}
    attempts = MAX_RETRIES + 1
    for attempt in range(1, attempts + 1):
        started = time.perf_counter()
        try:
            reply = rooms_api.request(method, path, headers=headers, **kwargs)
            outcome = f"status {reply.status_code}"
            kind = "error_answer" if reply.status_code >= 500 else None
        except httpx.ConnectTimeout:      # could not even connect in time
            outcome, kind = "connect timeout", "unreachable"
        except httpx.TimeoutException:    # connected, but no answer in time
            outcome, kind = "timeout", "too_slow"
        except httpx.TransportError as error:  # connection refused, reset ...
            outcome, kind = f"connection error ({type(error).__name__})", "unreachable"

        log_event("upstream_call", target=f"{method} {path}", attempt=attempt,
                  max_attempts=attempts, outcome=outcome,
                  duration_ms=round((time.perf_counter() - started) * 1000, 1))
        if kind is None:
            return reply

        if attempt < attempts:
            wait = BACKOFF_BASE * 2 ** (attempt - 1)
            log_event("retry", target=f"{method} {path}", attempt=attempt,
                      max_attempts=attempts, reason=outcome, wait_seconds=wait)
            time.sleep(wait)

    log_event("giving_up", target=f"{method} {path}", attempts=attempts, reason=outcome)
    status, code, message = FAILURES[kind]
    raise ApiError(status, code, f"{message} ({method} {path}: {outcome}, {attempts} attempts)")


def must_be(reply: httpx.Response, *allowed: int) -> None:
    """An answer we did not expect (for example a 422) means the other service is not what we think."""
    if reply.status_code not in allowed:
        log_event("unexpected_answer", status=reply.status_code, body=reply.text[:200])
        raise ApiError(502, "bad_gateway",
                       f"The Room Booking Service gave an unexpected answer ({reply.status_code})")


def overlaps(start_a: int, end_a: int, start_b: int, end_b: int) -> bool:
    return start_a < end_b and start_b < end_a


def result(exam: ExamRequest, booking_id: str, room_id: str, capacity: int | None) -> dict:
    return {"exam_id": exam.exam_id, "booking_id": booking_id, "room_id": room_id,
            "room_capacity": capacity, "course_code": exam.course_code,
            "date": str(exam.date), "start_hour": exam.start_hour,
            "end_hour": exam.end_hour, "students": exam.students}


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/config")
def config() -> dict:
    return {"rooms_url": ROOMS_URL, "timeout_seconds": TIMEOUT,
            "max_retries": MAX_RETRIES, "backoff_base_seconds": BACKOFF_BASE}


@app.post("/exams", status_code=201)
def schedule_exam(exam: ExamRequest, response: Response) -> dict:
    """Book the smallest free room that is large enough.

    201 booked now.            200 this exam was already booked (a repeated request).
    409 no free room / id used by another exam.      422 invalid data.
    502 the Room Booking Service answered with errors.   503 cannot be reached.
    504 too slow.
    """
    booking_id = f"exam-{exam.exam_id}"   # same exam -> same booking -> safe to retry
    purpose = f"Exam {exam.course_code}"

    # 1. Was this exam booked already?
    reply = call_rooms("GET", f"/bookings/{booking_id}")
    must_be(reply, 200, 404)
    if reply.status_code == 200:
        old = reply.json()
        same = (old["date"] == str(exam.date) and old["start_hour"] == exam.start_hour
                and old["end_hour"] == exam.end_hour and old["purpose"] == purpose)
        if not same:
            raise ApiError(409, "exam_id_in_use",
                           f"Exam id {exam.exam_id} is already used for another exam")
        response.status_code = 200
        return result(exam, booking_id, old["room_id"], None)

    # 2. Rooms that are large enough, smallest first.
    reply = call_rooms("GET", "/rooms")
    must_be(reply, 200)
    candidates = sorted((r for r in reply.json() if r["capacity"] >= exam.students),
                        key=lambda r: (r["capacity"], r["id"]))
    if not candidates:
        raise ApiError(409, "no_room_available", f"No room has room for {exam.students} students")

    # 3. Which rooms are busy at that time?
    reply = call_rooms("GET", "/bookings", params={"date": str(exam.date)})
    must_be(reply, 200)
    busy = {b["room_id"] for b in reply.json()
            if overlaps(exam.start_hour, exam.end_hour, b["start_hour"], b["end_hour"])}

    # 4. Book the first free candidate. A 409 or 404 means "try the next room".
    body = {"date": str(exam.date), "start_hour": exam.start_hour,
            "end_hour": exam.end_hour, "purpose": purpose}
    for room in candidates:
        if room["id"] in busy:
            continue
        reply = call_rooms("PUT", f"/bookings/{booking_id}", json={"room_id": room["id"], **body})
        must_be(reply, 200, 201, 404, 409)
        if reply.status_code in (200, 201):
            log_event("exam_booked", exam_id=exam.exam_id, room_id=room["id"])
            return result(exam, booking_id, room["id"], room["capacity"])

    raise ApiError(409, "no_room_available", "No free room is large enough at that time")
