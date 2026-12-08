# Lab Assignment 4: Making the Exam Scheduler Observable

**Name:** ____________________
**Course:** BSWE 4123 - Distributed Software Systems Laboratory

Both services (the Exam Scheduler and the Room Booking Service) now reject bad input at once with
a clear reason, answer every error in one format, and write one JSON log line for every request.
One request id follows a request through both services and through every retry.

## Files

| File | What it is |
|------|------------|
| `exam_scheduler_service.py` | Exam Scheduler Service (port 8002) |
| `bookings_service.py` | Room Booking Service (port 8001), with `ROOMS_DELAY` and `ROOMS_FAILURE_RATE` |
| `observability.py` | Used by both services: request id, JSON logs, the common error format |
| `send_requests.py` | The script that sends the 60 requests of step 4 |
| `analyze_logs.py` | Reads the JSON logs of both services and calculates the numbers of step 4 |
| `run_experiment.py` | Runs everything (the six situations of step 3 and the experiment of step 4) and writes the results into this README |
| `.gitignore` | Keeps the `logs/` folder out of Git |

## How to run

Install once: `python -m pip install fastapi uvicorn httpx`

**Everything at once** (about 2 minutes, close any service you started by hand, ports 8001 and 8002 must be free):

```
python run_experiment.py
```

It starts the services itself, causes the six situations, sends the 60 requests, writes the logs to
`logs/` and fills the results below. 

**By hand**, in two terminals inside this folder:

```
python -m uvicorn bookings_service:app --port 8001
python -m uvicorn exam_scheduler_service:app --port 8002
```

and in a third one `python send_requests.py http://127.0.0.1:8002 60`.
A failure rate is set with an environment variable before starting the Room Booking Service,
for example in PowerShell: `$env:ROOMS_FAILURE_RATE="0.3"` (on macOS/Linux: `ROOMS_FAILURE_RATE=0.3 python -m uvicorn ...`).

| Variable | Service | Default | Meaning |
|----------|---------|---------|---------|
| `ROOMS_FAILURE_RATE` | room service | `0` | chance that a request is answered with a 500 before it is processed |
| `ROOMS_DELAY` | room service | `0` | seconds to wait before every answer |
| `ROOMS_URL` | scheduler | `http://127.0.0.1:8001` | address of the Room Booking Service |
| `ROOMS_TIMEOUT` | scheduler | `2.0` | seconds to wait for one answer |
| `MAX_RETRIES` | scheduler | `3` | retries of a failed call (so 4 attempts) |
| `BACKOFF_BASE` | scheduler | `0.5` | first wait between retries, doubled each time (0.5, 1, 2 s) |

## 1. Validation

Every rule is checked and **all the problems are reported together**: the validator of the model
collects them in a list and raises one error at the end, so the office does not have to fix a request
one mistake at a time. Nothing is sent to another service before the request is valid.

| Field | Rule | Service |
|-------|------|---------|
| `exam_id` | must look like `EX-0042` (`EX-` and 3 to 6 digits) | scheduler |
| `course_code` | must look like `BSWE4321` (4 capital letters, 4 digits) | scheduler |
| `date` | must not be in the past | both |
| `start_hour` | 8 to 19 | both |
| `end_hour` | 9 to 20, and after `start_hour` | both |
| `students` | 1 to 500 | scheduler |
| `room_id` | 2 to 10 letters or digits, for example `B205` | room service |
| `purpose` | 3 to 200 characters | room service |
| room `capacity` | 1 to 500, and the `building` must not be empty | room service |
| booking id (in the URL) | 3 to 64 letters, digits, `-` or `_` | room service |

Example of the answer to a request with several problems (the format; the values depend on the request):

```json
{"error": {"code": "validation_error",
           "message": "The request has 5 problem(s). Fix them and send it again.",
           "request_id": "case-3",
           "details": [{"field": "exam_id", "problem": "must look like EX-0042 (EX- and 3 to 6 digits)"},
                       {"field": "course_code", "problem": "must look like BSWE4321 (4 capital letters, 4 digits)"},
                       {"field": "date", "problem": "must not be in the past"},
                       {"field": "end_hour", "problem": "must be after start_hour"},
                       {"field": "students", "problem": "must be between 1 and 500"}]}}
```

Limit: the rules above are checked after the types. If a field has the wrong type (for example
`"students": "many"`), that error is reported first, and the rule problems appear in the next answer.

## 2. One error format, a request id and JSON logs

**Error format.** Every error of both services (validation, 404, 409, the 5xx errors, an unknown URL, even a bug in
the code) is answered as `{"error": {"code", "message", "request_id", "details"}}`. `code` is a short word the
program can test (`validation_error`, `not_found`, `conflict`, `no_room_available`, `bad_gateway`, ...) and
`message` is for the person.

**Request id.** `observability.py` adds a middleware to each service. It takes the id from the `X-Request-ID`
header of the caller (if it is valid) or makes a new one, keeps it for the whole request, writes it in every log
line and error body and sends it back in the `X-Request-ID` header of the answer.

**Passing it on.** The scheduler sends the id of the request it is handling in the `X-Request-ID` header of **every
call** to the Room Booking Service, and since the header is built once before the retry loop, every retry has
the same id. So the id of the request is the same in both services.

**One JSON log line per request**, for example (the format):

```
{"ts": "...", "service": "rooms", "event": "request", "request_id": "req-017", "method": "GET", "path": "/rooms", "status": 200, "duration_ms": 1.2}
```

The scheduler also logs its other events with the same id: `upstream_call` (every attempt, with `attempt`,
`max_attempts`, the `outcome` and the time), `retry` (with `attempt`, the `reason` and `wait_seconds`),
`giving_up` and `exam_booked`. The Room Booking Service logs `injected_failure` when the failure rate makes a
request fail.

## 3. Status codes of the Exam Scheduler

| Status | `code` | When | Retried by the scheduler? |
|--------|--------|------|---------------------------|
| 201 / 200 | | exam booked / the same exam was already booked (a repeated request) | |
| 409 | `no_room_available`, `exam_id_in_use` | no free room is large enough, or the exam id belongs to another exam | no, it is a real answer |
| 422 | `validation_error` | bad input (nothing is sent to the Room Booking Service) | no |
| 502 | `bad_gateway` | the Room Booking Service answered with an error (5xx) on every attempt, or with an answer the scheduler does not expect | 5xx: yes |
| 503 | `service_unavailable` | the Room Booking Service cannot be reached (connection refused, or no connection in time) on every attempt | yes |
| 504 | `gateway_timeout` | the Room Booking Service was connected but too slow on every attempt | yes |

The scheduler decides between 502, 503 and 504 by what the last attempt looked like: an answer with a 5xx
status gives 502, a read timeout gives 504, and a refused connection or a connect timeout gives 503. I counted the
connect timeout as "cannot be reached" because on my Windows computer a stopped service did not refuse the
connection at once; the connection hung until the timeout (I saw this in Lab 3).

### The six situations I tested

<!-- BEGIN:run_info -->
_Not run yet. Run `python run_experiment.py` and this README is filled in._
<!-- END:run_info -->

<!-- BEGIN:cases -->
_The table of the six situations appears here after `python run_experiment.py`._
<!-- END:cases -->

## 4. The experiment: failure rate 0.3 and 60 requests

The Room Booking Service was started with `ROOMS_FAILURE_RATE=0.3` and the scheduler with the defaults
(timeout 2 s, 3 retries, waits of 0.5, 1 and 2 s). `send_requests.py` sent 60 `POST /exams` requests, one after
the other, each a new exam on a new day (so a free room always exists). One request makes 4 calls to the Room
Booking Service (`GET` the booking, `GET` the rooms, `GET` the bookings of the day, `PUT` the booking).

### Measured numbers (from the logs)

<!-- BEGIN:numbers -->
_The measured numbers appear here after `python run_experiment.py`._
<!-- END:numbers -->

The p50 and p95 are taken from the `duration_ms` of the `request` log lines of `POST /exams` in the scheduler
(nearest-rank method, all 60 requests).

### What I expected before measuring

Each attempt fails with probability 0.3, and a call is tried at most 4 times. So:

- A call gives up only if all 4 attempts fail: 0.3^4 = 0.0081. A request has 4 calls, so it gets a 502 with
  probability 1 - (1 - 0.0081)^4 = **3.2%**, about 2 of 60 requests.
- A request needs no retry at all if all its 4 calls work at the first attempt: 0.7^4 = **24%**. So about
  **76%** of the requests have at least one retry; about 97% still end with 201, so about 44 of the 60 succeed
  **only after a retry**, and about 14 on the first attempts.
- On average a call needs 1 + 0.3 + 0.09 + 0.027 = 1.42 attempts, so the Room Booking Service should see
  about 29% of its calls failing (the measured share above should be close to 30%), and the scheduler makes
  about 1.65 retries per request, about 100 in total.
- The time is almost only waiting between retries (a call itself takes a few milliseconds): the wait for a call
  that needs 0, 1, 2 or 3 retries is 0, 0.5, 1.5 or 3.5 s. Adding the 4 calls of a request gives a **p50 of about
  0.5 s** (a request with exactly one failed attempt) and a **p95 of about 4 s** (about three retries).

These are calculated from the probabilities, not measured. The measured values are in the table above; small
differences are normal with only 60 requests.

### The full trail of one request

A request that succeeded on a later attempt, with the lines of **both services** that have its request id, in time
order (the scheduler writes its `request` line last, when the answer is sent):

<!-- BEGIN:trail -->
_The trail appears here after `python run_experiment.py`._
<!-- END:trail -->

### How the request id helped

Without the id, the log of the Room Booking Service only shows a `GET` that failed with 500 at some moment, and
the log of the scheduler shows a retry at some moment. When many requests run at the same time, I could only
guess which lines belong together. With the id I look for one word (for example `grep req-017 logs/*.log` or the
filter of an editor) and get the whole story of one request from both services: the first attempt that
the Room Booking Service answered with 500, the `retry` line of the scheduler with the attempt number and the
reason, the attempt that worked, and the final status. The same id is also in the `X-Request-ID` header and in the
error body that the exams office receives, so when something fails for them they can give this one id to
whoever looks at the logs, and the 5xx errors that an injected failure produces can be told apart from real ones
by the `injected_failure` line with the same id.

## Notes

- The log files in `logs/` are not committed (they are in `.gitignore`).
- Both services keep their data in memory (as before): restarting the Room Booking Service empties it.
- The failure is injected **before** the Room Booking Service processes the request, so a failed attempt
  never changes anything, and retrying is always safe. The booking itself is also safe to retry in any case,
  because it is a `PUT` with an id made from the exam id (Lab 3).
