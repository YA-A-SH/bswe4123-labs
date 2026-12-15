"""Read the JSON logs of the client and both services (Lab Assignment 5, steps 3 and 4).

Usage:
    python analyze_logs.py LABEL client.log scheduler.log rooms.log

LABEL is the --run-label that was given to schedule-batch. The request ids of that run
start with it (for example  lost-EX-0003-9f2a), so one log file can hold several runs.

It prints, for the run: the time of one exam seen by the client, by the Exam Scheduler and
by the Room Booking Service (p50 and p95), and the trail of one exam whose first reply was lost.
Lines that are not JSON are ignored.
"""
import json
import math
import sys


def load(path) -> list[dict]:
    lines = []
    try:
        file = open(path, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return lines
    with file:
        for raw in file:
            raw = raw.strip()
            if raw.startswith("{"):
                try:
                    lines.append(json.loads(raw))
                except ValueError:
                    pass
    return lines


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile: the smallest value that is >= p% of the values."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def of_run(lines: list[dict], label: str) -> list[dict]:
    return [l for l in lines if str(l.get("request_id", "")).startswith(label + "-")]


def times(client, scheduler, rooms, label: str) -> dict:
    """The durations (ms) of the three points of view.

    client     one value per exam: the whole operation, with its retries and waits
    scheduler  one value per HTTP request that arrived at POST /exams (a retry is a new request)
    rooms      one value per request that arrived at the Room Booking Service
    """
    c = [l["duration_ms"] for l in of_run(client, label)
         if l.get("event") == "request" and l.get("method") == "POST"]
    s = [l["duration_ms"] for l in of_run(scheduler, label)
         if l.get("event") == "request" and l.get("method") == "POST" and l.get("path") == "/exams"]
    r = [l["duration_ms"] for l in of_run(rooms, label)
         if l.get("event") == "request" and l.get("path") != "/health"]
    return {"client": c, "scheduler": s, "rooms": r}


def batch_counts(client: list[dict], label: str) -> dict | None:
    done = [l for l in client if l.get("event") == "batch_done" and l.get("label") == label]
    return done[-1] if done else None


def trail_lines(request_id: str, *logs: list[dict]) -> list[str]:
    """All the lines of one request id, from all the logs, in time order."""
    chosen = [l for log in logs for l in log if l.get("request_id") == request_id]
    chosen.sort(key=lambda l: l.get("ts", ""))  # stable: same-millisecond lines keep their order
    out = []
    for l in chosen:
        rest = " ".join(f"{k}={v}" for k, v in l.items()
                        if k not in ("ts", "service", "event", "request_id"))
        out.append(f"{l['ts'][11:23]}  {l['service']:<9} {l['event']:<17} {rest}")
    return out


def lost_reply_request_ids(scheduler: list[dict], label: str) -> list[str]:
    return [l["request_id"] for l in of_run(scheduler, label) if l.get("event") == "reply_lost"]


def trail_of_lost_reply(client, scheduler, rooms, label: str) -> tuple[str | None, list[str]]:
    """The trail of the first exam of the run whose reply was lost and that was then recovered."""
    for request_id in lost_reply_request_ids(scheduler, label):
        replayed = any(l.get("event") == "idempotent_replay" and l["request_id"] == request_id
                       for l in scheduler)
        if replayed:
            return request_id, trail_lines(request_id, client, scheduler, rooms)
    return None, []


def check_bookings(bookings: list[dict]) -> dict:
    """Is there an exam with two bookings? Is a room used twice at the same time?

    An exam is the pair (course, date, start hour, end hour); its booking id is exam-<exam id>.
    """
    per_id, per_exam = {}, {}
    for b in bookings:
        per_id[b["id"]] = per_id.get(b["id"], 0) + 1
        exam = (b.get("purpose"), b["date"], b["start_hour"], b["end_hour"])
        per_exam.setdefault(exam, []).append(b["id"])
    double_exam = {e: ids for e, ids in per_exam.items() if len(ids) > 1}
    clashes = []
    for i, a in enumerate(bookings):
        for b in bookings[i + 1:]:
            if (a["room_id"] == b["room_id"] and a["date"] == b["date"]
                    and a["start_hour"] < b["end_hour"] and b["start_hour"] < a["end_hour"]):
                clashes.append((a["id"], b["id"]))
    return {"bookings": len(bookings), "distinct_ids": len(per_id),
            "exams_with_two_bookings": len(double_exam), "room_clashes": len(clashes),
            "ok": not double_exam and not clashes and len(per_id) == len(bookings)}


def table_row(name: str, values: list[float]) -> str:
    if not values:
        return f"| {name} | 0 | - | - |"
    return f"| {name} | {len(values)} | {percentile(values, 50):.0f} ms | {percentile(values, 95):.0f} ms |"


def times_table(t: dict) -> str:
    return ("| Seen by | Measurements | p50 | p95 |\n|---|---|---|---|\n"
            + table_row("Client (one value per exam, retries included)", t["client"]) + "\n"
            + table_row("Exam Scheduler (one value per request to `POST /exams`)", t["scheduler"]) + "\n"
            + table_row("Room Booking Service (one value per request it received)", t["rooms"]))


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit("usage: python analyze_logs.py LABEL client.log scheduler.log rooms.log")
    label, client, scheduler, rooms = sys.argv[1], *(load(p) for p in sys.argv[2:])
    print(times_table(times(client, scheduler, rooms, label)))
    print()
    request_id, lines = trail_of_lost_reply(client, scheduler, rooms, label)
    print(f"Trail of {request_id}:" if request_id else "No exam lost its reply in this run.")
    print("\n".join(lines))
