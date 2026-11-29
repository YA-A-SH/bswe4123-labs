"""Client for the Exam Scheduler Service: shows the main cases and their status codes.

Usage (both services running, Room Booking Service freshly started):
    python try_exams.py http://localhost:8002
"""
import sys
import time

import httpx

base = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8002"


def exam(exam_id="ex-001", course="BSWE4321", date="2026-12-20", start=9, end=11, students=45):
    return {"exam_id": exam_id, "course_code": course, "date": date,
            "start_hour": start, "end_hour": end, "students": students}


def show(label, client, payload, expected):
    t0 = time.perf_counter()
    r = client.post("/exams", json=payload)
    seconds = time.perf_counter() - t0
    verdict = "OK" if r.status_code == expected else "MISMATCH"
    print(f"{label:<52} -> {r.status_code} (expected {expected}) {verdict}  {seconds:.2f} s")
    print(f"      {r.text[:150]}")
    return r.status_code == expected


with httpx.Client(base_url=base, timeout=60.0) as c:
    print("GET /config ->", c.get("/config").json(), "\n")
    ok = [
        show("45 students -> smallest room that fits (A110, 60)", c, exam(), 201),
        show("same exam sent again (retry) -> no second booking", c, exam(), 200),
        show("same id, different hours -> conflict", c, exam(start=13, end=15), 409),
        show("45 students, same time, other exam -> next room", c,
             exam("ex-002", "BSWE3311"), 201),
        show("45 students, same time, third exam -> both big rooms taken", c,
             exam("ex-003", "BSWE3420"), 409),
        show("10 students, same time -> smallest room (B101)", c,
             exam("ex-004", "BSWE2210", students=10), 201),
        show("500 students -> no room large enough", c, exam("ex-005", students=500), 409),
        show("end before start -> invalid", c, exam("ex-006", start=11, end=9), 422),
    ]
print(f"\n{sum(ok)} of {len(ok)} gave the expected status.")
sys.exit(0 if all(ok) else 1)
