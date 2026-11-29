Lab Assignment 3: The Exam Scheduler Service
Systems Laboratory

The Exam Scheduler Service (port 8002) books a room for an exam. To do this it calls the Room Booking Service (port 8001) from Lab Assignment 2. It picks the smallest room that is large enough and free at that time. It also has to work when the Room Booking Service is slow or down, and it must never book the same exam twice.

Files
File	What it is
exam_scheduler_service.py	The Exam Scheduler Service (port 8002)
bookings_service.py	The Room Booking Service I used: my Lab 2 service plus a delay (ROOMS_DELAY) and four demo rooms
try_exams.py	Client that tries the main cases and prints the status codes
time_exam.py	Client that sends one exam and prints the status code and the time (used for step 4)
How to run

Both services are started from the lab3-assignment folder, each in its own terminal:

python -m uvicorn bookings_service:app --port 8001
python -m uvicorn exam_scheduler_service:app --port 8002

Then, in a third terminal: python try_exams.py http://localhost:8002. The docs are at http://localhost:8002/docs and the settings in use at http://localhost:8002/config.

Settings (environment variables)

They are read when a service starts, so I restart the service after changing one.

Variable	Service	Default	Meaning
ROOMS_URL	scheduler	http://localhost:8001	address of the Room Booking Service
ROOMS_TIMEOUT	scheduler	2.0	seconds to wait for one answer
MAX_RETRIES	scheduler	3	how many times a failed call is retried
BACKOFF_BASE	scheduler	0.5	first wait between retries, doubled every time
ROOMS_DELAY	room service	0	seconds to wait before every answer
SEED_ROOMS	room service	1	start with 4 demo rooms (B101: 20, B205: 30, A110: 60, HALL1: 150)

In Windows PowerShell I set a variable like this, and then start the service in the same terminal:

$env:ROOMS_DELAY="0.5"
python -m uvicorn bookings_service:app --port 8001

On macOS or Linux: ROOMS_DELAY=0.5 uvicorn bookings_service:app --port 8001.

Note about localhost. On my Windows computer the first request through localhost took about 2 seconds (see the first line of section 3). When I started the scheduler with ROOMS_URL=http://127.0.0.1:8001 the same first request took 0.08 s. I used the 127.0.0.1 address for the retry test and for the measurements in section 4, so that this delay does not change my numbers.

1. How POST /exams works

The body has exam_id, course_code, date, start_hour, end_hour and students.

GET /bookings/exam-<exam_id>: is this exam already booked? If yes, with the same data, the answer is 200 and the existing booking. If the data is different, the answer is 409.
GET /rooms: keep the rooms with capacity >= students, the smallest first. If there are none, the answer is 409.
GET /bookings?date=...: find the rooms that are busy at that time. Two bookings overlap when new.start < old.end and old.start < new.end.
PUT /bookings/exam-<exam_id> for the first free room. If it works, the answer is 201. If the room is refused (409) because somebody booked it in the meantime, the scheduler tries the next room. If no room is left, the answer is 409.
If the Room Booking Service cannot be reached after all the retries, the answer is 503.

Invalid data (end before start, 0 students, ...) is rejected with 422 by Pydantic.

2. Retries with exponential backoff

A call to the Room Booking Service is retried when it fails with a timeout, a connection error or a 5xx answer. The wait before retry number n is BACKOFF_BASE * 2^(n-1), that is 0.5, 1, 2, 4 ... seconds. After MAX_RETRIES retries the scheduler gives up and answers 503.

A 404 or a 409 is never retried. These are real answers ("it does not exist", "it conflicts"). If I ask again I get the same answer, so retrying only wastes time.

Why the booking request is safe to retry

The danger is a lost reply: the Room Booking Service creates the booking, the answer never arrives, and the scheduler asks again. I prevent a second booking in three ways:

The booking id is built from the exam id (exam-<exam_id>). The same exam always means the same booking. The server does not invent a new id for every request.
The booking is made with PUT /bookings/{id}, which is idempotent (as in Assignment 2). If the id already exists with the same data, the service answers 200 and creates nothing. The overlap check is skipped for an id that already exists, so a retry never conflicts with itself.
Before looking for a room, the scheduler asks if exam-<exam_id> already exists. This matters if the exams office sends the whole POST /exams again. Without this check the scheduler would search again, and since the best room is now taken by this exam itself, it could book a second, bigger room. With the check it just returns the existing booking (200).
Retry test: restarting the Room Booking Service during a request

With the default MAX_RETRIES=3 the waits add up to only 3.5 s, which is too short to restart a service by hand. For this test I started the scheduler with MAX_RETRIES=5 (the waits can add up to 0.5 + 1 + 2 + 4 + 8 = 15.5 s). Steps:

Start both services. Stop the Room Booking Service with Ctrl+C.
In another terminal run python time_exam.py retry-01. It waits while the scheduler retries.
Start the Room Booking Service again.
Run the same python time_exam.py retry-01 a second time and look at GET /bookings.

Log of the scheduler (it failed twice, then the service was back and the booking was made):

11:54:51 WARNING GET /bookings/exam-retry-01 failed: timeout. Retry 1 of 5 in 0.5 s
11:54:54 WARNING GET /bookings/exam-retry-01 failed: timeout. Retry 2 of 5 in 1.0 s
11:54:55 INFO HTTP Request: GET http://127.0.0.1:8001/bookings/exam-retry-01 "HTTP/1.1 404 Not Found"
11:54:55 INFO HTTP Request: GET http://127.0.0.1:8001/rooms "HTTP/1.1 200 OK"
11:54:55 INFO HTTP Request: GET http://127.0.0.1:8001/bookings?date=2026-12-21 "HTTP/1.1 200 OK"
11:54:55 INFO HTTP Request: PUT http://127.0.0.1:8001/bookings/exam-retry-01 "HTTP/1.1 201 Created"
INFO:     127.0.0.1:55056 - "POST /exams HTTP/1.1" 201 Created

Output of the client, first run (the request that was retrying):

config: {'rooms_url': 'http://127.0.0.1:8001', 'timeout_seconds': 2.0, 'max_retries': 5, 'backoff_base_seconds': 0.5}
POST /exams retry-01: status 201, time 5.76 s
{"exam_id":"retry-01","booking_id":"exam-retry-01","room_id":"B205","room_capacity":30,"course_code":"BSWE4321","date":"2026-12-21","start_hour":9,"end_hour":11,"students":25}

Output of the client, second run (the same request again):

config: {'rooms_url': 'http://127.0.0.1:8001', 'timeout_seconds': 2.0, 'max_retries': 5, 'backoff_base_seconds': 0.5}
POST /exams retry-01: status 200, time 0.02 s
{"exam_id":"retry-01","booking_id":"exam-retry-01","room_id":"B205","room_capacity":null,"course_code":"BSWE4321","date":"2026-12-21","start_hour":9,"end_hour":11,"students":25}

GET /bookings of the Room Booking Service after both runs. There is exactly one booking:

[{"room_id":"B205","date":"2026-12-21","start_hour":9,"end_hour":11,"purpose":"Exam BSWE4321","id":"exam-retry-01"}]

What I see in the results:

The first run took 5.76 s: about 2 s for the first failed attempt, 0.5 s of waiting, 2 s for the second failed attempt, 1 s of waiting, and then the third attempt worked.
The second run answered 200 in 0.02 s and the log of the Room Booking Service shows no new PUT. The exam is booked once, so the retry was safe.
The failures show as timeout and not as connection error. On my Windows computer a connection to a stopped service does not fail at once; it hangs until the timeout.
3. Output of try_exams.py

The Room Booking Service was freshly started before this run. The first request took 2.15 s because I used localhost here (see the note in "How to run").

GET /config -> {'rooms_url': 'http://localhost:8001', 'timeout_seconds': 2.0, 'max_retries': 3, 'backoff_base_seconds': 0.5}

45 students -> smallest room that fits (A110, 60)    -> 201 (expected 201) OK  2.15 s
      {"exam_id":"ex-001","booking_id":"exam-ex-001","room_id":"A110","room_capacity":60,"course_code":"BSWE4321","date":"2026-12-20","start_hour":9,"end_ho
same exam sent again (retry) -> no second booking    -> 200 (expected 200) OK  0.01 s
      {"exam_id":"ex-001","booking_id":"exam-ex-001","room_id":"A110","room_capacity":null,"course_code":"BSWE4321","date":"2026-12-20","start_hour":9,"end_
same id, different hours -> conflict                 -> 409 (expected 409) OK  0.01 s
      {"detail":"Exam id ex-001 is already used for another exam"}
45 students, same time, other exam -> next room      -> 201 (expected 201) OK  0.04 s
      {"exam_id":"ex-002","booking_id":"exam-ex-002","room_id":"HALL1","room_capacity":150,"course_code":"BSWE3311","date":"2026-12-20","start_hour":9,"end_
45 students, same time, third exam -> both big rooms taken -> 409 (expected 409) OK  0.03 s
      {"detail":"No free room is large enough at that time"}
10 students, same time -> smallest room (B101)       -> 201 (expected 201) OK  0.04 s
      {"exam_id":"ex-004","booking_id":"exam-ex-004","room_id":"B101","room_capacity":20,"course_code":"BSWE2210","date":"2026-12-20","start_hour":9,"end_ho
500 students -> no room large enough                 -> 409 (expected 409) OK  0.02 s
      {"detail":"No room has room for 500 students"}
end before start -> invalid                          -> 422 (expected 422) OK  0.01 s
      {"detail":[{"type":"value_error","loc":["body"],"msg":"Value error, end_hour must be greater than start_hour","input":{"exam_id":"ex-006","course_code

8 of 8 gave the expected status.
4. Delay and timeout

One POST /exams for a new exam makes 4 calls to the Room Booking Service: GET the booking, GET the rooms, GET the bookings of the day, and PUT the booking. Every call waits ROOMS_DELAY seconds before it is answered. I measured with python time_exam.py <new exam id>, with MAX_RETRIES=3 (waits of 0.5, 1 and 2 s between the attempts), restarting the services before each measurement.

ROOMS_DELAY (s)	ROOMS_TIMEOUT (s)	Status code	Response time (s)	What happened
0.2	2	201	0.99	Fast. All 4 calls were answered in time.
1.5	2	201	6.17	Booked, but slow. No call timed out, but the 4 calls added up.
3	1	503	7.59	Failed. Every attempt of the first call timed out.

Before measuring I worked out what to expect: 4 x 0.2 = 0.8 s, then 4 x 1.5 = 6 s, then 4 attempts x 1 s + the waits 0.5 + 1 + 2 = 7.5 s. The measured times are a little higher (0.99, 6.17 and 7.59). The small difference is the normal cost of each HTTP call and of starting the connection. The answer of the last measurement was {"detail":"Room Booking Service unavailable (timeout) after 4 attempts"}.

The trade-off
A short timeout fails fast, but it can fail for nothing. In the third row the Room Booking Service was working. It only needed 3 s per answer and I only waited 1 s. So the scheduler said "unavailable" (503) although nothing was broken. The client cannot tell a slow service from a dead one; it can only wait for a time and then guess.
A long timeout lets slow answers succeed, but it makes the user wait. In the second row nothing failed, but the answer took 6 s. The timeout is counted for each call, not for the whole request, so the waiting time of the request is the sum of all the calls.
Retries make the waiting longer. In the worst case the client waits (retries + 1) x timeout + the backoff waits. With timeout 1 and 3 retries that is 4 x 1 + 3.5 = 7.5 s, which is what I measured in the third row. The retries also send the same request again to a service that is already slow, which adds load to it.
A timeout does not cancel the work on the server. If the scheduler gives up on a PUT, the Room Booking Service may still finish and create the booking. This is why the booking must be idempotent (same id, PUT): the next try gives the same booking instead of a second one.
The right value depends on the job. For a person at the exams office who clicks a button, I would use a short timeout and a clear 503 message, so he is not waiting for many seconds. For a job at night that books 500 exams, I would use a longer timeout and more retries, because nobody is waiting and a completed job is worth more than a fast failure. A good timeout is a bit longer than the normal time of one call (for example 2 or 3 times as long), not as short as possible.
Limitations
Both services keep their data in memory (as in Lab 2). When the Room Booking Service restarts it loses its bookings. SEED_ROOMS=1 brings the four demo rooms back after a restart.
The scheduler stores nothing itself. The Room Booking Service is the only place where bookings are kept.