"""exams.py - command-line client for the Exams Office (Lab Assignment 5).

Commands (run  python exams.py --help  or  python exams.py <command> --help):

    rooms                              list the rooms
    schedule EXAM_ID COURSE DATE START END STUDENTS
                                       schedule one exam
    show EXAM_ID                       show the booking of one exam
    schedule-batch FILE.csv            schedule every exam of a CSV file

Every command prints one clear line per result, with the request id.

What the client does about failures
  * Every operation gets ONE Idempotency-Key and ONE request id. Every retry of the
    operation sends the same key and the same request id.
  * It retries (3 times, waiting 0.5 s, 1 s, 2 s) when there was no answer (timeout,
    connection error) or the answer was a 5xx error. It never retries a 4xx answer:
    the same request would get the same answer.
  * POST is retried only when it carries a key. Without a key (--no-key) a lost reply
    makes the result "unknown", because sending again could book the exam twice.
  * A request that is invalid is reported with ALL its problems.

Logs: one JSON line per event, same fields as the services (ts, service, event,
request_id, ...), in logs/client.log (change it with --log-file, "-" = standard error).

Exit code: 0 everything fine, 1 something was rejected, 2 something failed or is unknown.
"""
import argparse
import csv
import datetime
import json
import os
import sys
import time
import uuid
from pathlib import Path

import httpx

SERVICE = "client"
DEFAULT_SCHEDULER = os.getenv("EXAMS_SCHEDULER_URL", "http://127.0.0.1:8002")
DEFAULT_ROOMS = os.getenv("EXAMS_ROOMS_URL", "http://127.0.0.1:8001")
TIMEOUT = 3.0        # seconds to wait for one answer
RETRIES = 3          # extra attempts after the first one
BACKOFF = 0.5        # wait before the first retry, doubled after each retry

_log_target = None   # a file object, or None for standard error


# ---------------------------------------------------------------------------
# Logging: the same format as the services (see observability.py)
# ---------------------------------------------------------------------------
def log_event(event: str, request_id: str = "-", **fields) -> None:
    line = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds"),
            "service": SERVICE, "event": event, "request_id": request_id}
    line.update(fields)
    print(json.dumps(line), file=_log_target or sys.stderr, flush=True)


def open_log(path: str) -> None:
    global _log_target
    if path != "-":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        _log_target = open(path, "a", encoding="utf-8")


# ---------------------------------------------------------------------------
# One operation = one key + one request id + up to 1 + RETRIES attempts
# ---------------------------------------------------------------------------
class Outcome:
    """What happened to one operation."""

    def __init__(self):
        self.request_id = "-"
        self.status = None          # HTTP status of the last answer, None = no answer at all
        self.body = None            # JSON of the last answer (or None)
        self.replay = False         # the server said: this is a saved answer
        self.attempts = 0
        self.unanswered = 0         # attempts that got no answer (timeout, connection error)
        self.elapsed_ms = 0.0       # the whole operation, retries and waits included
        self.last_problem = ""      # why the last attempt failed, in words

    @property
    def answered(self) -> bool:
        return self.status is not None

    @property
    def error(self) -> dict:
        if isinstance(self.body, dict) and isinstance(self.body.get("error"), dict):
            return self.body["error"]
        return {}


def make_request_id(label: str, exam_id: str = "") -> str:
    parts = [p for p in (label, exam_id, uuid.uuid4().hex[:4]) if p]
    return "-".join(parts)[:64]


def send(client: httpx.Client, method: str, url: str, *, request_id: str, json_body=None,
         key: str | None = None, retries: int = RETRIES, backoff: float = BACKOFF,
         sleep=time.sleep) -> Outcome:
    """Send a request and retry what can be retried. Never raises for HTTP problems."""
    out = Outcome()
    out.request_id = request_id
    headers = {"X-Request-ID": request_id}
    if key:
        headers["Idempotency-Key"] = key

    # POST may only be sent again if a key protects it. GET, PUT and DELETE are safe by nature.
    may_retry = method != "POST" or key is not None
    attempts = retries + 1 if may_retry else 1
    started = time.perf_counter()

    for attempt in range(1, attempts + 1):
        out.attempts = attempt
        t0 = time.perf_counter()
        try:
            reply = client.request(method, url, headers=headers, json=json_body)
            out.status = reply.status_code
            out.replay = reply.headers.get("Idempotent-Replay") == "true"
            try:
                out.body = reply.json()
            except ValueError:
                out.body = None
            outcome = f"status {reply.status_code}"
            retry_it = reply.status_code >= 500
        except httpx.TimeoutException:
            out.status, out.body, out.replay = None, None, False
            out.unanswered += 1
            outcome, retry_it = "timeout", True
        except httpx.TransportError as error:
            out.status, out.body, out.replay = None, None, False
            out.unanswered += 1
            outcome, retry_it = f"connection error ({type(error).__name__})", True
        out.last_problem = outcome

        log_event("attempt", request_id, method=method, url=url, attempt=attempt,
                  max_attempts=attempts, outcome=outcome,
                  duration_ms=round((time.perf_counter() - t0) * 1000, 1))
        if not retry_it:
            break
        if attempt < attempts:
            wait = backoff * 2 ** (attempt - 1)
            log_event("retry", request_id, attempt=attempt, reason=outcome, wait_seconds=wait)
            sleep(wait)
        else:
            log_event("giving_up", request_id, attempts=attempts, reason=outcome,
                      retried=may_retry)

    out.elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    path = url.split("://", 1)[-1].split("/", 1)[-1]
    log_event("request", request_id, method=method, path="/" + path.split("?")[0],
              status=out.status, attempts=out.attempts, replay=out.replay,
              duration_ms=out.elapsed_ms)
    return out


# ---------------------------------------------------------------------------
# Turning an outcome into one clear line
# ---------------------------------------------------------------------------
def classify(out: Outcome) -> str:
    """new | replayed | rejected | failed | unknown"""
    if not out.answered:
        return "unknown"
    if out.status in (200, 201):
        return "replayed" if (out.replay or out.status == 200) else "new"
    if 400 <= out.status < 500:
        return "rejected"
    return "failed"


def describe(exam_id: str, out: Outcome, key: str | None) -> list[str]:
    """The lines to print for a scheduled exam (first line + one line per problem)."""
    kind, rid, body = classify(out), out.request_id, out.body or {}
    if kind in ("new", "replayed"):
        room = body.get("room_id", "?")
        when = f"{body.get('date', '?')} {body.get('start_hour', '?')}:00-{body.get('end_hour', '?')}:00"
        if kind == "new":
            first = f"BOOKED    [{rid}] {exam_id}: room {room}, {when} (new booking, status {out.status})"
        else:
            how = "answer saved earlier, nothing was booked again" if out.replay else "it was booked before"
            first = f"ALREADY   [{rid}] {exam_id}: room {room}, {when} ({how}, status {out.status})"
        if out.unanswered:
            first += f" - after {out.unanswered} lost reply/replies"
        return [first]

    error = out.error
    if kind == "rejected":
        lines = [f"REJECTED  [{rid}] {exam_id}: status {out.status} {error.get('code', '')} - "
                 f"{error.get('message', 'the request was refused')}"]
        for item in error.get("details", []):
            lines.append(f"            - {item.get('field')}: {item.get('problem')}")
        return lines
    if kind == "failed":
        return [f"FAILED    [{rid}] {exam_id}: status {out.status} {error.get('code', '')} - "
                f"{error.get('message', 'server error')} (after {out.attempts} attempt(s)). "
                f"Nothing is booked; it is safe to run the same command again."]
    # unknown
    advice = (f"The exam may or may not be booked. Check with: python exams.py show {exam_id}"
              if key is None else
              f"It is safe to run the same command again with --key {key}: it cannot book twice.")
    note = "" if key else " (no key, so I did not retry)"
    return [f"UNKNOWN   [{rid}] {exam_id}: no answer after {out.attempts} attempt(s){note}. {advice}"]


def exit_code(kinds) -> int:
    kinds = set(kinds)
    if kinds & {"failed", "unknown"}:
        return 2
    return 1 if "rejected" in kinds else 0


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def exam_payload(exam_id, course, date, start, end, students) -> dict:
    """Numbers are sent as numbers; text that is not a number is sent as it is, so that the
    server reports it together with the other problems."""
    def number(text):
        try:
            return int(text)
        except (TypeError, ValueError):
            return text
    return {"exam_id": exam_id, "course_code": course, "date": date,
            "start_hour": number(start), "end_hour": number(end), "students": number(students)}


def schedule_one(client, args, payload: dict, key: str | None, request_id: str) -> tuple[str, Outcome]:
    out = send(client, "POST", f"{args.scheduler}/exams", request_id=request_id,
               json_body=payload, key=key, retries=args.retries, backoff=args.backoff)
    return classify(out), out


def cmd_rooms(client, args) -> int:
    out = send(client, "GET", f"{args.rooms}/rooms", request_id=make_request_id("rooms"),
               retries=args.retries, backoff=args.backoff)
    if not out.answered or out.status != 200:
        print(f"UNKNOWN   [{out.request_id}] could not read the rooms ({out.last_problem})")
        return 2
    print(f"[{out.request_id}] {len(out.body)} room(s):")
    for room in sorted(out.body, key=lambda r: r["capacity"]):
        print(f"  {room['id']:<8} building {room['building']:<6} capacity {room['capacity']}")
    return 0


def cmd_schedule(client, args) -> int:
    payload = exam_payload(args.exam_id, args.course, args.date, args.start, args.end, args.students)
    key = None if args.no_key else (args.key or f"cli-{uuid.uuid4().hex[:12]}")
    kind, out = schedule_one(client, args, payload, key, make_request_id("cli", args.exam_id))
    for line in describe(args.exam_id, out, key):
        print(line)
    if key:
        print(f"          key: {key}")
    return exit_code([kind])


def cmd_show(client, args) -> int:
    out = send(client, "GET", f"{args.rooms}/bookings/exam-{args.exam_id}",
               request_id=make_request_id("cli", args.exam_id), retries=args.retries,
               backoff=args.backoff)
    rid = out.request_id
    if not out.answered:
        print(f"UNKNOWN   [{rid}] {args.exam_id}: no answer from the Room Booking Service")
        return 2
    if out.status == 200:
        b = out.body
        print(f"FOUND     [{rid}] {args.exam_id}: room {b['room_id']}, {b['date']} "
              f"{b['start_hour']}:00-{b['end_hour']}:00, {b['purpose']}")
        return 0
    if out.status == 404:
        print(f"NOT FOUND [{rid}] {args.exam_id}: there is no booking for this exam")
        return 1
    print(f"FAILED    [{rid}] {args.exam_id}: status {out.status}")
    return 2


def cmd_batch(client, args) -> int:
    with open(args.file, newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    print(f"{len(rows)} exam(s) in {args.file}; scheduler {args.scheduler}")
    counts = {"new": 0, "replayed": 0, "rejected": 0, "failed": 0, "unknown": 0}
    recovered = retried = done = 0
    started = time.perf_counter()
    kinds = []

    for row in rows:
        if args.stop_after is not None and done >= args.stop_after:
            print(f"STOPPED   after {done} exam(s), as asked (--stop-after). "
                  f"Run the same command again to continue.")
            log_event("batch_stopped", request_id="-", done=done, total=len(rows))
            break
        exam_id = (row.get("exam_id") or "").strip()
        payload = exam_payload(exam_id, (row.get("course_code") or "").strip(),
                               (row.get("date") or "").strip(), row.get("start_hour"),
                               row.get("end_hour"), row.get("students"))
        key = f"batch-{exam_id}"      # derived from the exam id: the same row always has the same key
        kind, out = schedule_one(client, args, payload, key,
                                 make_request_id(args.run_label, exam_id))
        for line in describe(exam_id, out, key):
            print(line)
        counts[kind] += 1
        kinds.append(kind)
        retried += out.attempts > 1
        recovered += (out.unanswered > 0 and kind in ("new", "replayed"))
        done += 1

    seconds = round(time.perf_counter() - started, 1)
    print(f"\nSummary: {done} of {len(rows)} exam(s) handled in {seconds} s")
    print(f"  new        {counts['new']:>3}   (booked now)")
    print(f"  replayed   {counts['replayed']:>3}   (already booked, the saved answer was sent again)")
    print(f"  rejected   {counts['rejected']:>3}   (the request itself is wrong; see the lines above)")
    print(f"  failed     {counts['failed']:>3}   (server error; safe to run the file again)")
    print(f"  unknown    {counts['unknown']:>3}   (no answer at all; safe to run the file again)")
    print(f"  needed a retry: {retried}; answered only after a lost reply: {recovered}")
    log_event("batch_done", request_id="-", label=args.run_label, handled=done, total=len(rows),
              seconds=seconds, retried=retried, recovered_after_lost_reply=recovered, **counts)
    if args.stop_after is not None and done < len(rows):
        return 3
    return exit_code(kinds)


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="exams.py", description="Client of the Exams Office.")
    parser.add_argument("--scheduler", default=DEFAULT_SCHEDULER, help="address of the Exam Scheduler")
    parser.add_argument("--rooms", default=DEFAULT_ROOMS, help="address of the Room Booking Service")
    parser.add_argument("--timeout", type=float, default=TIMEOUT, help="seconds to wait for one answer")
    parser.add_argument("--retries", type=int, default=RETRIES, help="how many times to retry")
    parser.add_argument("--backoff", type=float, default=BACKOFF, help="first wait between retries")
    parser.add_argument("--log-file", default="logs/client.log", help='JSON log file ("-" = standard error)')
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("rooms", help="list the rooms")

    one = sub.add_parser("schedule", help="schedule one exam")
    for name in ("exam_id", "course", "date", "start", "end", "students"):
        one.add_argument(name)
    one.add_argument("--key", help="Idempotency-Key to use (default: a new random one)")
    one.add_argument("--no-key", action="store_true",
                     help="send without a key: no retry, a lost reply gives 'unknown'")

    show = sub.add_parser("show", help="show the booking of one exam")
    show.add_argument("exam_id")

    batch = sub.add_parser("schedule-batch", help="schedule all the exams of a CSV file")
    batch.add_argument("file")
    batch.add_argument("--stop-after", type=int, metavar="N",
                       help="stop after N exams (to try a run that is interrupted)")
    batch.add_argument("--run-label", default="batch",
                       help="start of the request ids of this run (default: batch)")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    open_log(args.log_file)
    commands = {"rooms": cmd_rooms, "schedule": cmd_schedule, "show": cmd_show,
                "schedule-batch": cmd_batch}
    with httpx.Client(timeout=args.timeout) as client:
        return commands[args.command](client, args)


if __name__ == "__main__":
    sys.exit(main())
