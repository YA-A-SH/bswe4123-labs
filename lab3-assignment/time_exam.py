"""Send ONE exam to the Exam Scheduler Service and print the status code and the time.

Usage:
    python time_exam.py <exam_id> [scheduler_url]
Use a new exam id for every run (or restart the Room Booking Service), because a
repeated id is answered from the existing booking and would be faster.

Example:
    python time_exam.py t-01
"""
import sys
import time

import httpx

exam_id = sys.argv[1] if len(sys.argv) > 1 else "t-01"
base = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8002"
payload = {"exam_id": exam_id, "course_code": "BSWE4321", "date": "2026-12-21",
           "start_hour": 9, "end_hour": 11, "students": 25}

with httpx.Client(base_url=base, timeout=120.0) as c:
    print("config:", c.get("/config").json())
    t0 = time.perf_counter()
    r = c.post("/exams", json=payload)
    seconds = time.perf_counter() - t0
print(f"POST /exams {exam_id}: status {r.status_code}, time {seconds:.2f} s")
print(r.text)
