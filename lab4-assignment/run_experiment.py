"""Run the whole Lab 4 experiment and write the results into README.md.

    python run_experiment.py

It needs: fastapi, uvicorn and httpx installed, and the ports 8001 and 8002 free
(close the services you started by hand). It does this, about 2 minutes in total:

  Part 1: starts the two services with different settings, causes six situations
          (201, 409, 422, 502, 503, 504) and records what the Exam Scheduler answers.
  Part 2: starts the services again with a failure rate of 0.3 in the Room Booking
          Service, runs send_requests.py (60 requests) and reads the JSON logs of both
          services (analyze_logs.py) for the numbers and for one full trail.

The logs are written to the folder logs/ (they are not committed, see .gitignore).
The results are written between the <!-- BEGIN:... --> and <!-- END:... --> marks of README.md.
"""
import datetime
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

import analyze_logs

HERE = Path(__file__).resolve().parent
LOGS = HERE / "logs"
ROOMS_PORT, SCHED_PORT = 8001, 8002
SCHED = f"http://127.0.0.1:{SCHED_PORT}"
FAST_RETRIES = {"MAX_RETRIES": "2", "BACKOFF_BASE": "0.1"}  # keeps parts 1's failures quick


class Stack:
    """The two services, started with the given settings and stopped at the end."""

    def __init__(self, label, rooms_env=None, sched_env=None, start_rooms=True):
        self.label, self.start_rooms = label, start_rooms
        self.rooms_env, self.sched_env = rooms_env or {}, sched_env or {}
        self.procs = []

    def _start(self, module, port, env, log_name):
        LOGS.mkdir(exist_ok=True)
        log_file = open(LOGS / log_name, "w", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", f"{module}:app", "--port", str(port),
             "--log-level", "warning"],
            cwd=HERE, stdout=log_file, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUNBUFFERED": "1", **env})
        self.procs.append((proc, log_file))
        url = f"http://127.0.0.1:{port}"
        for _ in range(100):  # wait up to 20 s until the service answers
            if proc.poll() is not None:
                raise RuntimeError(f"{module} stopped at start-up. Read logs/{log_name}")
            try:
                if httpx.get(url + "/health", timeout=1.0).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.2)
        raise RuntimeError(f"{module} did not start. Is port {port} already in use?")

    def __enter__(self):
        if self.start_rooms:
            self._start("bookings_service", ROOMS_PORT, self.rooms_env, f"rooms_{self.label}.log")
        self._start("exam_scheduler_service", SCHED_PORT, self.sched_env, f"scheduler_{self.label}.log")
        return self

    def __exit__(self, *exc):
        for proc, log_file in self.procs:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            log_file.close()
        time.sleep(0.5)  # let the ports free up


def exam(exam_id, students=25, days=2, **changes):
    payload = {"exam_id": exam_id, "course_code": "BSWE4321",
               "date": str(datetime.date.today() + datetime.timedelta(days=days)),
               "start_hour": 9, "end_hour": 11, "students": students}
    payload.update(changes)
    return payload


def post(payload, request_id):
    reply = httpx.post(f"{SCHED}/exams", json=payload, headers={"X-Request-ID": request_id}, timeout=60.0)
    try:
        code = reply.json().get("error", {}).get("code", "")
    except ValueError:
        code = ""
    print(f"  {request_id}: {reply.status_code} {code}")
    return reply.status_code, code


def part1():
    """Six situations. Returns the rows of the table."""
    yesterday = str(datetime.date.today() - datetime.timedelta(days=1))
    rows = []

    def row(n, situation, how, expected, result, advice):
        status, code = result
        rows.append((n, situation, how, status, code, advice))
        if status != expected:
            print(f"  !! expected {expected} but got {status}")

    print("Part 1: the six situations")
    with Stack("cases_normal"):
        row(1, "A normal exam", "valid request, 25 students",
            201, post(exam("EX-0101"), "case-1"),
            "Nothing. The room is booked; tell the teacher the room in the answer.")
        post(exam("EX-0201", students=100, days=3), "case-2-first")  # takes the only room for 100+
        row(2, "No room is free", "a second exam for 100 students at the same time (only HALL1 is big enough)",
            409, post(exam("EX-0202", students=100, days=3), "case-2"),
            "Choose another time or another day, or split the exam in two rooms.")
        row(3, "Bad input", "several mistakes in one request: wrong exam id and course code, a day in the past, "
            "end before start, 0 students",
            422, post(exam("bad id", students=0, course_code="abc", date=yesterday,
                           start_hour=12, end_hour=10), "case-3"),
            "Do not send it again as it is. Correct everything listed in `details`, then send it.")
    with Stack("cases_502", rooms_env={"ROOMS_FAILURE_RATE": "1"}, sched_env=FAST_RETRIES):
        row(4, "The Room Booking Service answers with an error", "its failure rate is 1, so every call fails with 500",
            502, post(exam("EX-0301"), "case-4"),
            "The data is fine. Wait a few minutes and try again; if it stays, tell IT and give them the request id.")
    with Stack("cases_503", start_rooms=False,
               sched_env={**FAST_RETRIES, "ROOMS_URL": "http://127.0.0.1:8099"}):
        row(5, "The Room Booking Service cannot be reached", "the scheduler points to a port where nothing is running",
            503, post(exam("EX-0401"), "case-5"),
            "The service is down. Try again later; ask IT to start the Room Booking Service.")
    with Stack("cases_504", rooms_env={"ROOMS_DELAY": "2"},
               sched_env={**FAST_RETRIES, "ROOMS_TIMEOUT": "0.5"}):
        row(6, "The Room Booking Service is too slow", "it waits 2 s before every answer, the scheduler waits only 0.5 s",
            504, post(exam("EX-0501"), "case-6"),
            "It is overloaded, not broken. Try again in a minute; if it keeps happening, tell IT.")
    return rows


def part2():
    """50+ requests with a failure rate of 0.3. Returns the numbers and the trail (markdown)."""
    print("Part 2: 60 requests, failure rate 0.3 (takes about a minute)")
    with Stack("B", rooms_env={"ROOMS_FAILURE_RATE": "0.3"}):
        sent = subprocess.run([sys.executable, "send_requests.py", SCHED, "60"], cwd=HERE,
                              capture_output=True, text=True)
        (LOGS / "send_requests.out").write_text(sent.stdout + sent.stderr, encoding="utf-8")
        print(sent.stdout[-300:] + sent.stderr[-300:])
    report = analyze_logs.analyze(analyze_logs.load(LOGS / "scheduler_B.log"),
                                  analyze_logs.load(LOGS / "rooms_B.log"))
    return analyze_logs.to_markdown(report)


def fill(text, name, content):
    pattern = re.compile(rf"(<!-- BEGIN:{name} -->\n).*?(\n<!-- END:{name} -->)", re.S)
    if not pattern.search(text):
        print(f"(README has no mark for '{name}')")
        return text
    return pattern.sub(lambda m: m.group(1) + content.rstrip("\n") + m.group(2), text)


def main():
    rows = part1()
    table = ("| # | Situation | How I caused it | Status | Error `code` | What the office should do next |\n"
             "|---|-----------|-----------------|--------|--------------|--------------------------------|\n"
             + "\n".join(f"| {n} | {s} | {h} | **{st}** | `{c}` | {a} |" for n, s, h, st, c, a in rows))
    numbers, trail = part2()
    when = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    readme = HERE / "README.md"
    text = readme.read_text(encoding="utf-8")
    for name, content in (("run_info", f"_Results produced by `run_experiment.py` on {when}._"),
                          ("cases", table), ("numbers", numbers), ("trail", trail)):
        text = fill(text, name, content)
    readme.write_text(text, encoding="utf-8")
    print("\nREADME.md updated. Look at it, then commit it (not the logs folder).")


if __name__ == "__main__":
    main()
