"""Send many exam requests to the Exam Scheduler Service, one after the other.

Usage:
    python send_requests.py [scheduler_url] [count]
    python send_requests.py http://127.0.0.1:8002 60

Every request is a new exam (EX-0001, EX-0002 ...) on a new day, so a room is always free
and the answer depends only on how well the services handle failures. Every request gets
its own request id (req-001, req-002 ...), sent in the X-Request-ID header, so that it can
be followed in the logs of both services.
"""
import collections
import datetime
import sys
import time

import httpx

base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8002"
count = int(sys.argv[2]) if len(sys.argv) > 2 else 60

today = datetime.date.today()
statuses = collections.Counter()

with httpx.Client(base_url=base, timeout=60.0) as client:
    for i in range(1, count + 1):
        request_id = f"req-{i:03d}"
        payload = {"exam_id": f"EX-{i:04d}", "course_code": "BSWE4321",
                   "date": str(today + datetime.timedelta(days=1 + i)),
                   "start_hour": 9, "end_hour": 11, "students": 10}
        started = time.perf_counter()
        reply = client.post("/exams", json=payload, headers={"X-Request-ID": request_id})
        seconds = time.perf_counter() - started
        statuses[reply.status_code] += 1
        print(f"{request_id}  {payload['exam_id']}  -> {reply.status_code}  {seconds:.2f} s")

print(f"\n{count} requests sent. Status codes: {dict(sorted(statuses.items()))}")
