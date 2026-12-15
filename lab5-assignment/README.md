# Lab Assignment 5 - A Safe Client for the Exams Office

**Name:** ______________________  **Student ID:** ______________  **Course:** BSWE4123

This folder contains a command-line client for the Exams Office (`exams.py`), the two services
from Labs 3 and 4, and the scripts I use to test them. The new work in this lab is: the client,
the `Idempotency-Key` support of `POST /exams`, a way to make the Exam Scheduler lose replies,
and the experiment with a CSV file of 40 exams.

> **How to read the numbers in this README.** Every table has two parts.
> The part called **Measured** is written by `run_experiment.py` when it runs on a computer
> (it replaces the text between the `<!-- BEGIN -->` and `<!-- END -->` marks).
> The part called **Expected (calculated, not measured)** is what I worked out from the code and
> from the settings of the experiment. It is there so I can compare it with the measured numbers.
> I did not measure the expected numbers, and I do not call them measurements.

## 1. Files

| File | What it is |
|---|---|
| `exams.py` | The client: `rooms`, `schedule`, `show`, `schedule-batch` |
| `exam_scheduler_service.py` | Exam Scheduler (port 8002), now with `Idempotency-Key` and lost-reply injection |
| `bookings_service.py` | Room Booking Service (port 8001), same as Lab 4 |
| `observability.py` | Request ids, JSON logs and the common error format, shared by both services |
| `exams.csv` | 40 exams (36 correct, 4 with mistakes on purpose) |
| `analyze_logs.py` | Reads the three JSON logs: p50/p95 and the trail of one exam |
| `run_experiment.py` | Runs everything below with one command and fills in this README |
| `.gitignore` | Keeps `logs/` out of git (the assignment says not to commit log files) |

## 2. How to run it

Install once (Python 3.11 or newer):

```
python -m pip install fastapi uvicorn httpx
```

### Everything with one command

```
python run_experiment.py
```

It needs ports 8001 and 8002 to be free. It takes about 2 minutes. It starts and stops the services
itself, so you do not need any other terminal. At the end it writes the results into this README. The logs
are in `logs/` (not committed).

### By hand (three terminals)

Terminal 1, Room Booking Service:

```
# Windows PowerShell
$env:ROOMS_DELAY="0.03"
python -m uvicorn bookings_service:app --port 8001
# Linux / macOS
ROOMS_DELAY=0.03 python -m uvicorn bookings_service:app --port 8001
```

Terminal 2, Exam Scheduler (this one loses the first reply of every 3rd booked exam):

```
# Windows PowerShell
$env:LOSE_FIRST_REPLY_EVERY="3"
python -m uvicorn exam_scheduler_service:app --port 8002
# Linux / macOS
LOSE_FIRST_REPLY_EVERY=3 python -m uvicorn exam_scheduler_service:app --port 8002
```

Terminal 3, the client:

```
python exams.py rooms
python exams.py schedule EX-9001 BSWE4123 2027-06-30 9 11 25 --key demo-key-1
python exams.py show EX-9001
python exams.py schedule-batch exams.csv --stop-after 15 --run-label runA
python exams.py schedule-batch exams.csv --run-label runB
```

The client's JSON log is written to `logs/client.log`. If the Exam Scheduler and the Room Booking Service
write to the terminal, redirect them to `logs/scheduler.log` and `logs/rooms.log` to analyse them:

```
python analyze_logs.py lost logs/client.log logs/scheduler.log logs/rooms.log
```

The dates in `exams.csv` are in June 2027. The scheduler refuses dates in the past, so after June 2027
the dates in the file must be changed to later ones.

## 3. What I built

### 3.1 The client (`exams.py`)

| Command | What it does |
|---|---|
| `rooms` | Lists the rooms, smallest first |
| `schedule EXAM_ID COURSE DATE START END STUDENTS` | Schedules one exam. Options: `--key` (use my own key), `--no-key` (send without a key) |
| `show EXAM_ID` | Shows the booking of one exam (`FOUND` / `NOT FOUND`) |
| `schedule-batch FILE.csv` | Schedules every row. Options: `--stop-after N`, `--run-label NAME` |

Every result is one clear line with the request id in square brackets: `BOOKED`, `ALREADY`, `REJECTED`,
`FAILED` or `UNKNOWN`. A rejected request lists **every** problem the server found, one per line. If no
answer arrives the line says `UNKNOWN` and explains what to do, because the exam may or may not be booked.

Rules I gave the client:

* One operation gets **one request id and one `Idempotency-Key`**. Every retry sends the same two.
* It retries 3 times (waiting 0.5 s, 1 s, 2 s) when there was no answer (timeout, connection error) or the
  answer was 5xx. It never retries a 4xx, because the same request would get the same answer.
* It retries `POST` **only when it has a key**. Without a key a lost reply gives `UNKNOWN` and the client
  does not try again: a second `POST` could book the exam twice.
* In `schedule-batch` the key is `batch-<exam id>` (for example `batch-EX-0007`). The same row always
  has the same key, so the file can be run again and again.
* The timeout for one answer is 3 seconds.
* It writes JSON lines with the same fields as the services (`ts`, `service`, `event`, `request_id`, ...).
  The events are `attempt`, `retry`, `giving_up` and `request` (one line per operation, with `duration_ms`).

### 3.2 `Idempotency-Key` in `POST /exams`

The scheduler keeps, in memory, for each key: a fingerprint of the request body, the status and the answer.

| What arrives | What the scheduler does |
|---|---|
| A key it has not seen | Books the exam, saves the answer under the key |
| The same key, the same body | Sends the saved answer again (same status) with the header `Idempotent-Replay: true`. It does not call the Room Booking Service at all |
| The same key, a different body | `422` with the code `idempotency_key_reused` |
| A key with strange characters | `422` |
| No key | Works as before |

Things I decided:

* Only successful answers (200/201) are saved. An error is not saved, so a retry after an error is a real
  new attempt.
* There is one lock per key. If two requests with the same key arrive at the same moment, one waits and then
  gets the saved answer, so the exam is booked once.
* If the scheduler restarts, the saved answers are lost. The second safety net is the booking id
  `exam-<exam id>`: a request for an exam that is already booked is answered with `200` and the same
  booking, without a second booking. The client counts that as "replayed" too.

### 3.3 Losing the first replies (fault injection)

`LOSE_FIRST_REPLY_EVERY=N` makes the scheduler book every N-th new exam normally, and then hold its reply
for `LOSE_REPLY_HOLD` seconds (4.0 by default). The client waits only 3 seconds, so it gives up: from its side
the reply is lost, although the exam **is** booked. Only the first reply is lost. The retry of the client, with
the same key, gets the saved answer at once. The scheduler logs the event `reply_lost`.

I chose "every 3rd new booking" and not a random chance so that the result can be calculated before the run.

## 4. Step 3: stop the batch, run it again, lose the replies

`exams.csv` has 40 rows. Rows 8, 17, 26 and 35 are wrong on purpose:

| Row | Mistake | Expected answer |
|---|---|---|
| EX-0008 | course code in small letters, end hour before start hour, 0 students | 422, 3 problems |
| EX-0017 | 600 students | 422, 1 problem |
| EX-0026 | 200 students (the biggest room has 150 seats) | 409 `no_room_available` |
| EX-35 | exam id too short and a date in the past | 422, 2 problems |

The other 36 rows are three exams per day, at 8-10, 10-12 and 13-15, so no two of them compete for a room.

Runs:

* **A**: `--stop-after 15` (the client stops by itself after 15 exams, like a crash).
* **B**: the same file again, to the end, on the same system.
* **C**: a new, empty system whose scheduler loses the first reply of every 3rd booked exam, and the whole file.

### Measured

<!-- BEGIN:run_info -->
_Not run yet. Run `python run_experiment.py`; it replaces this line with the date of the run._
<!-- END:run_info -->

<!-- BEGIN:counts -->
_Not run yet. `run_experiment.py` writes the table of new / replayed / rejected here._
<!-- END:counts -->

<!-- BEGIN:checks -->
_Not run yet. `run_experiment.py` writes the check "no exam has two bookings" here._
<!-- END:checks -->

### Expected (calculated, not measured)

Run A handles rows 1 to 15. Row 8 is wrong, so 14 exams are booked and 1 is rejected.
Run B sends all 40 rows again. The first 14 correct rows have the same keys, so their saved answers are sent
again (14 replayed). The 22 correct rows that were not sent yet are booked (22 new). The four wrong rows are
rejected (4, one of them for the second time). 14 + 22 = 36 bookings.
In run C, 36 exams are booked, and every 3rd one (3rd, 6th, ... 36th = 12 exams) loses its first reply. The client
times out, retries with the same key and receives the saved answer. So 24 are answered at once (new),
12 are answered after a lost reply (replayed), 4 are rejected, and the client makes 12 retries.

| Run | Exams handled | new | replayed | rejected | failed | unknown | needed a retry | answered only after a lost reply |
|---|---|---|---|---|---|---|---|---|
| A: stopped after 15 | 15 of 40 | 14 | 0 | 1 | 0 | 0 | 0 | 0 |
| B: same file again | 40 of 40 | 22 | 14 | 4 | 0 | 0 | 0 | 0 |
| C: replies are lost | 40 of 40 | 24 | 12 | 4 | 0 | 0 | 12 | 12 |

| When | Bookings | Exams with two bookings | Room used twice at one time |
|---|---|---|---|
| After run A | 14 | 0 | 0 |
| After run B | 36 | 0 | 0 |
| After run C | 36 | 0 | 0 |

Why no exam can have two bookings: the booking id is `exam-<exam id>`, the Room Booking Service refuses a
second booking with an id that is already used by different data, and the scheduler's key lets a retry reuse the
first answer. `run_experiment.py` still checks it by reading all the bookings and looking for two bookings of
the same exam and for two bookings of the same room at the same time.

### The two small experiments

<!-- BEGIN:idempotency -->
_Not run yet. `run_experiment.py` writes here the output of: same key + same body, then same key + a different body._
<!-- END:idempotency -->

Expected: the first command prints `BOOKED ... room B205 ... (new booking, status 201)`. The same command again
prints `ALREADY ... (answer saved earlier, nothing was booked again, status 201)`. With 45 students and the same
key it prints `REJECTED ... status 422 idempotency_key_reused`. There is 1 booking `exam-EX-9001` at the end.
(Room B205 has 30 seats and B101 only 20, so 25 students go to B205.)

<!-- BEGIN:unknown -->
_Not run yet. `run_experiment.py` writes here the output of a lost reply without a key._
<!-- END:unknown -->

Expected: with `--no-key` and a lost reply the client prints `UNKNOWN ... no answer after 1 attempt(s) (no key, so I
did not retry)`, after waiting 3 seconds. `show EX-9101` then prints `FOUND`, which proves that "unknown" does not
mean "not booked". Scheduling it again with a key prints `ALREADY ... it was booked before, status 200` and there
is still 1 booking.

## 5. Step 4: p50 and p95

I use the nearest-rank percentile. The Room Booking Service waits 30 ms (`ROOMS_DELAY=0.03`) before every answer,
so the times are easy to see. The client timeout is 3 s, the lost reply is held 4 s, the client waits 0.5 s before
its retry.

* **client**: one value per exam, measured by the client from the first attempt until the final answer. It
  includes the retries and the waiting.
* **scheduler**: one value per HTTP request that reaches `POST /exams`. A retry is another request.
* **Room Booking Service**: one value per request it receives (the scheduler makes up to 4 per exam).

### Measured

<!-- BEGIN:times -->
_Not run yet. `run_experiment.py` writes the p50 and p95 tables of run B and run C here._
<!-- END:times -->

### Expected (calculated, not measured)

My assumptions: a call to the Room Booking Service takes about 30 ms of delay plus about 2 to 5 ms of work, so
about 35 ms. A new exam needs 4 such calls (check the booking, rooms, bookings of the day, `PUT`), so about
140 ms. A saved answer or a validation error needs no call, so it takes a few milliseconds. These are estimates
for the shape of the result; a slower computer gives larger numbers.

**Run C** (the scheduler loses 12 replies):

| Seen by | Measurements | p50 | p95 |
|---|---|---|---|
| Client | 40 | about 0.15 s | about 3.5 s |
| Exam Scheduler | 52 (40 + 12 retries) | about 0.14 s | about 4.2 s |
| Room Booking Service | about 140 | about 35 ms | about 40 ms |

**Run B** (no lost replies):

| Seen by | Measurements | p50 | p95 |
|---|---|---|---|
| Client | 40 | about 0.14 s | about 0.16 s |
| Exam Scheduler | 40 | about 0.14 s | about 0.15 s |
| Room Booking Service | about 90 | about 35 ms | about 40 ms |

How I got the numbers of run C: of the 40 exams, 4 are rejected (a few ms, one of them about 70 ms because the
scheduler first asks the rooms), 24 are normal (about 140 ms) and 12 lose their reply. A lost exam takes the client
3 s (the timeout) + 0.5 s (the wait) + a few ms (the saved answer), so about 3.5 s. These 12 exams are 30% of the
file, so the p95 (the 38th of 40 values) is one of them, and the p50 (the 20th value) is a normal exam.

### Why the three views are different

1. The **client** sees the longest time for each exam, because it includes the network, the retries and the
   waiting between them. For a normal exam it is only a little more than the scheduler (a few milliseconds of
   HTTP).
2. The **Exam Scheduler** sees less than the client for a normal exam, because it only measures from the moment
   the request reached it until it sent its answer. But for a lost reply it is **higher** than the client: the
   scheduler held the reply for 4 s (it does not know that the client gave up after 3 s), and then logs 4.1 s
   for that request. The retry is a separate, very fast request (a few ms). This is why the scheduler's p95 can
   be larger than the client's p95 although the client "waited more" for the whole exam.
3. The **Room Booking Service** sees the smallest numbers: only its own work and its 30 ms delay. It does not see
   the scheduler's own work, the network between the services, nor the waiting of the client. It was called
   only once per booking: when the retry arrived, the scheduler answered from its saved answers and did not call
   the Room Booking Service again. This is also why the Room Booking Service has no slow requests at all in run C.

So a slow exam seen by the client can be caused by the network or a lost reply, even if both services are fast.
Only the three logs together, joined by the request id, show where the time went.

## 6. The trail of an exam whose first reply was lost

### Measured

<!-- BEGIN:trail -->
_Not run yet. `run_experiment.py` writes here the log lines of one exam with a lost reply, from the client, the scheduler and the Room Booking Service, in time order._
<!-- END:trail -->

### Expected sequence (derived from the code, not from a log)

For an exam like EX-0003 (the 3rd booked exam) with the request id `lost-EX-0003-xxxx`, I expect these events,
all with the same request id:

1. `client attempt 1` sends `POST /exams` with `Idempotency-Key: batch-EX-0003`.
2. The scheduler makes 4 `upstream_call` (check booking, rooms, bookings, `PUT`) and the Room Booking
   Service logs 4 `request` lines with the same id. The scheduler logs `exam_booked`.
3. The scheduler logs `reply_lost` and waits 4 s.
4. After 3 s the client logs `attempt 1 ... outcome=timeout` and `retry ... wait_seconds=0.5`.
5. After 0.5 s `client attempt 2` sends the same request with the same key and the same request id.
6. The scheduler logs `idempotent_replay`, and a `request` line with status 201 and a few ms. The Room Booking
   Service logs nothing for this attempt.
7. The client logs `attempt 2 ... status 201` and its `request` line (`attempts=2`, `replay=True`, about 3.5 s).
8. About 0.5 s later, when the 4 s are over, the scheduler logs the `request` line of the first attempt
   (status 201, about 4.1 s). It is the last line of the trail although it belongs to the first attempt.

## 7. Limits

* The saved answers are in memory: after a restart of the scheduler they are gone. A retry is still safe,
  because of the booking id, but it gets status 200 and not the saved 201.
* A retry after a 5xx can be a retry of a retry: the scheduler already retries the Room Booking Service
  3 times, and then the client may send the whole request 3 more times. It is safe because of the key, but it can
  take long (the client's waits alone are 0.5 + 1 + 2 s).
* The lost reply is simulated by holding the reply, not by cutting the connection. For the client the effect
  is the same: a timeout.
