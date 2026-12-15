"""Run the whole Lab 5 experiment and write the results into README.md.

    python run_experiment.py

Needs fastapi, uvicorn and httpx installed and the ports 8001 and 8002 free (close any
service you started by hand). It takes about 2 minutes and does this:

  1. Idempotency-Key:  same key + same body -> saved answer;  same key + other body -> 422.
  2. A lost reply without a key: the client says "unknown"; `show` proves the exam was booked.
  3. exams.csv (40 rows) on a clean system:
        run A: stopped after 15 exams (--stop-after 15)
        run B: the same file again, to the end
  4. exams.csv on a new clean system whose scheduler loses the first reply of every 3rd
     booked exam (LOSE_FIRST_REPLY_EVERY=3): run "lost".
  After runs B and "lost" it asks the Room Booking Service for all bookings and checks that no exam
  has two of them. Then it reads the three JSON logs for p50/p95 and for one full trail.

Logs go to the folder logs/ (not committed, see .gitignore). The results are written between
the <!-- BEGIN:... --> and <!-- END:... --> marks of README.md.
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
ROOMS = f"http://127.0.0.1:{ROOMS_PORT}"
SCHED = f"http://127.0.0.1:{SCHED_PORT}"
CSV_FILE = "exams.csv"
ROOMS_DELAY = "0.03"   # every answer of the Room Booking Service takes 30 ms more: times are easier to see
HOLD = 4.0             # a lost reply is held back this long (the client waits only 3 s)


class Stack:
    """Both services, started fresh (empty memory) with the given settings and stopped at the end."""

    def __init__(self, label, sched_env=None):
        self.label, self.sched_env = label, sched_env or {}
        self.dir = LOGS / label
        self.procs = []

    def _start(self, module, port, env, log_name):
        self.dir.mkdir(parents=True, exist_ok=True)
        log_file = open(self.dir / log_name, "w", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", f"{module}:app", "--port", str(port),
             "--log-level", "warning"],
            cwd=HERE, stdout=log_file, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUNBUFFERED": "1", **env})
        self.procs.append((proc, log_file))
        for _ in range(100):  # wait up to 20 s until the service answers
            if proc.poll() is not None:
                raise RuntimeError(f"{module} stopped at start-up. Read logs/{self.label}/{log_name}")
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.0).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.2)
        raise RuntimeError(f"{module} did not start. Is port {port} already in use?")

    def __enter__(self):
        self._start("bookings_service", ROOMS_PORT, {"ROOMS_DELAY": ROOMS_DELAY}, "rooms.log")
        self._start("exam_scheduler_service", SCHED_PORT,
                    {"ROOMS_URL": ROOMS, **self.sched_env}, "scheduler.log")
        return self

    def __exit__(self, *exc):
        if "LOSE_FIRST_REPLY_EVERY" in self.sched_env:
            time.sleep(HOLD + 1)   # lost replies are still being held: let their log lines be written
        for proc, log_file in self.procs:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            log_file.close()
        time.sleep(0.5)        # let the ports free up

    # --- helpers -----------------------------------------------------------
    def client(self, name, *args):
        """Run exams.py with this stack's client log. Returns (exit code, printed text)."""
        done = subprocess.run(
            [sys.executable, "exams.py", "--scheduler", SCHED, "--rooms", ROOMS,
             "--log-file", str(self.dir / "client.log"), *args],
            cwd=HERE, capture_output=True, text=True)
        text = f"$ python exams.py {' '.join(args)}\n{done.stdout}{done.stderr}"
        (self.dir / f"{name}.out").write_text(text, encoding="utf-8")
        print(text.rstrip() + f"\n(exit code {done.returncode})\n")
        return done.returncode, done.stdout

    def bookings(self):
        return httpx.get(f"{ROOMS}/bookings", timeout=10.0).json()

    def logs(self):
        return (analyze_logs.load(self.dir / "client.log"),
                analyze_logs.load(self.dir / "scheduler.log"),
                analyze_logs.load(self.dir / "rooms.log"))


def code_block(text):
    return "```\n" + text.strip("\n") + "\n```"


def section_idempotency():
    print("== 1. Idempotency-Key ==")
    with Stack("idem") as s:
        a = ["schedule", "EX-9001", "BSWE4123", "2027-06-30", "9", "11", "25", "--key", "demo-key-1"]
        _, o1 = s.client("1_first", *a)
        _, o2 = s.client("2_same_key_same_body", *a)
        _, o3 = s.client("3_same_key_other_body", *a[:-3], "45", "--key", "demo-key-1")
        n = len([b for b in s.bookings() if b["id"] == "exam-EX-9001"])
    return "\n".join([
        "1. First request:\n" + code_block(o1),
        "2. The same key and the same body again:\n" + code_block(o2),
        "3. The same key with a different body (45 students instead of 25):\n" + code_block(o3),
        f"Bookings with the id `exam-EX-9001` in the Room Booking Service afterwards: **{n}**."])


def section_unknown():
    print("== 2. A lost reply, without a key ==")
    with Stack("unknown", {"LOSE_FIRST_REPLY_EVERY": "1", "LOSE_REPLY_HOLD": str(HOLD)}) as s:
        a = ["schedule", "EX-9101", "BSWE4321", "2027-06-30", "9", "11", "25"]
        _, o1 = s.client("1_no_key", *a, "--no-key")
        _, o2 = s.client("2_show", "show", "EX-9101")
        _, o3 = s.client("3_again_with_key", *a, "--key", "demo-key-2")
        n = len([b for b in s.bookings() if b["id"] == "exam-EX-9101"])
    return "\n".join([
        "1. The scheduler books the exam but loses the reply; the client has no key, so it does not retry:\n"
        + code_block(o1),
        "2. Looking at the booking:\n" + code_block(o2),
        "3. Now I schedule it again with a key. The booking already exists, so nothing is booked twice:\n"
        + code_block(o3),
        f"Bookings with the id `exam-EX-9101` afterwards: **{n}**."])


def count_row(name, c):
    if not c:
        return f"| {name} | - | - | - | - | - | - | - | - |"
    return (f"| {name} | {c['handled']} of {c['total']} | {c['new']} | {c['replayed']} | {c['rejected']} "
            f"| {c['failed']} | {c['unknown']} | {c['retried']} | {c['recovered_after_lost_reply']} |")


def check_text(name, report):
    verdict = "OK" if report["ok"] else "PROBLEM"
    return (f"| {name} | {report['bookings']} | {report['distinct_ids']} | "
            f"{report['exams_with_two_bookings']} | {report['room_clashes']} | **{verdict}** |")


def section_batch():
    print("== 3. Stopped and repeated batch ==")
    with Stack("batch") as s:
        s.client("run_A", "schedule-batch", CSV_FILE, "--stop-after", "15", "--run-label", "runA")
        after_a = analyze_logs.check_bookings(s.bookings())
        s.client("run_B", "schedule-batch", CSV_FILE, "--run-label", "runB")
        after_b = analyze_logs.check_bookings(s.bookings())
        client, scheduler, rooms = s.logs()
    counts = {"A": analyze_logs.batch_counts(client, "runA"), "B": analyze_logs.batch_counts(client, "runB")}
    times = {k: analyze_logs.times(client, scheduler, rooms, f"run{k}") for k in "AB"}
    return counts, {"after A": after_a, "after B": after_b}, times


def section_lost():
    print("== 4. Scheduler that loses replies ==")
    with Stack("lost", {"LOSE_FIRST_REPLY_EVERY": "3", "LOSE_REPLY_HOLD": str(HOLD)}) as s:
        s.client("run_lost", "schedule-batch", CSV_FILE, "--run-label", "lost")
        report = analyze_logs.check_bookings(s.bookings())
    client, scheduler, rooms = s.logs()
    counts = analyze_logs.batch_counts(client, "lost")
    times = analyze_logs.times(client, scheduler, rooms, "lost")
    request_id, lines = analyze_logs.trail_of_lost_reply(client, scheduler, rooms, "lost")
    lost = len(analyze_logs.lost_reply_request_ids(scheduler, "lost"))
    return counts, report, times, request_id, lines, lost


def fill(text, name, content):
    pattern = re.compile(rf"(<!-- BEGIN:{name} -->\n).*?(\n<!-- END:{name} -->)", re.S)
    if not pattern.search(text):
        print(f"(README has no mark for '{name}')")
        return text
    return pattern.sub(lambda m: m.group(1) + content.rstrip("\n") + m.group(2), text)


def main():
    idem = section_idempotency()
    unknown = section_unknown()
    counts_ab, checks_ab, times_ab = section_batch()
    counts_c, check_c, times_c, trail_id, trail, lost = section_lost()

    counts = ("| Run | Exams handled | new | replayed | rejected | failed | unknown "
              "| needed a retry | answered only after a lost reply |\n"
              "|---|---|---|---|---|---|---|---|---|\n"
              + count_row("A: stopped after 15", counts_ab["A"]) + "\n"
              + count_row("B: same file again, to the end", counts_ab["B"]) + "\n"
              + count_row("C: replies are lost (new system)", counts_c))
    checks = ("| When | Bookings in the Room Booking Service | Different booking ids | "
              "Exams with two bookings | Room used twice at one time | Result |\n"
              "|---|---|---|---|---|---|\n"
              + check_text("After run A", checks_ab["after A"]) + "\n"
              + check_text("After run B", checks_ab["after B"]) + "\n"
              + check_text("After run C", check_c))
    times_text = (f"**Run C** (the scheduler lost {lost} replies):\n\n" + analyze_logs.times_table(times_c)
                  + "\n\n**Run B** (no lost replies, 22 new bookings and 14 saved answers):\n\n"
                  + analyze_logs.times_table(times_ab["B"]))
    trail_text = (f"Exam request `{trail_id}`:\n\n" + code_block("\n".join(trail)) if trail_id
                  else "No exam lost its reply in this run.")
    when = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    readme = HERE / "README.md"
    text = readme.read_text(encoding="utf-8")
    for name, content in (("run_info", f"_Results produced by `run_experiment.py` on {when}._"),
                          ("idempotency", idem), ("unknown", unknown), ("counts", counts),
                          ("checks", checks), ("times", times_text), ("trail", trail_text)):
        text = fill(text, name, content)
    readme.write_text(text, encoding="utf-8")
    print("README.md updated. Read it, then commit it (not the logs folder).")


if __name__ == "__main__":
    main()
