"""Read the JSON logs of both services and report the numbers of Lab 4, step 4.

Usage:
    python analyze_logs.py scheduler.log rooms.log

It prints: the status codes of POST /exams, how many succeeded only after a retry,
p50 and p95 of the time of POST /exams, the failure rate seen by the Room Booking Service,
and the full trail (both services) of one request that succeeded on a later attempt.
Lines that are not JSON (Python warnings, for example) are ignored.
"""
import collections
import json
import math
import sys


def load(path: str) -> list[dict]:
    lines = []
    with open(path, encoding="utf-8", errors="replace") as file:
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


def trail_lines(request_id: str, *logs: list[dict]) -> list[str]:
    """All the lines of one request, from all the logs, in time order."""
    chosen = [line for log in logs for line in log if line.get("request_id") == request_id]
    chosen.sort(key=lambda line: line.get("ts", ""))  # stable: same-millisecond lines keep their order
    out = []
    for line in chosen:
        rest = " ".join(f"{k}={v}" for k, v in line.items()
                        if k not in ("ts", "service", "event", "request_id"))
        out.append(f"{line['ts'][11:23]}  {line['service']:<9} {line['event']:<14} {rest}")
    return out


def analyze(scheduler: list[dict], rooms: list[dict]) -> dict:
    posts = [l for l in scheduler if l.get("event") == "request"
             and l.get("method") == "POST" and l.get("path") == "/exams"]
    retries = collections.Counter(l["request_id"] for l in scheduler if l.get("event") == "retry")
    succeeded = [r for r in posts if r["status"] in (200, 201)]
    after_retry = [r for r in succeeded if retries[r["request_id"]] > 0]
    times = [r["duration_ms"] for r in posts]

    room_calls = [l for l in rooms if l.get("event") == "request" and l.get("path") != "/health"]
    room_errors = [l for l in room_calls if l["status"] >= 500]

    trail_id = None
    if after_retry:  # the shortest story that still has a retry in it
        trail_id = min(after_retry, key=lambda r: (retries[r["request_id"]], r["ts"]))["request_id"]

    return {
        "total": len(posts),
        "by_status": dict(sorted(collections.Counter(r["status"] for r in posts).items())),
        "succeeded": len(succeeded),
        "first_try": len(succeeded) - len(after_retry),
        "after_retry": len(after_retry),
        "retries_total": sum(retries.values()),
        "p50_ms": percentile(times, 50) if times else None,
        "p95_ms": percentile(times, 95) if times else None,
        "room_calls": len(room_calls),
        "room_errors": len(room_errors),
        "trail_request_id": trail_id,
        "trail": trail_lines(trail_id, scheduler, rooms) if trail_id else [],
    }


def to_markdown(r: dict) -> tuple[str, str]:
    """Two text blocks for the README: the numbers, and the trail."""
    rate = r["room_errors"] / r["room_calls"] if r["room_calls"] else 0
    numbers = (
        f"| Measure | Value |\n|---|---|\n"
        f"| Requests sent (`POST /exams`) | {r['total']} |\n"
        f"| Status codes | {r['by_status']} |\n"
        f"| Succeeded on the first attempt of every call | {r['first_try']} |\n"
        f"| **Succeeded only after at least one retry** | **{r['after_retry']}** |\n"
        f"| Retries made in total | {r['retries_total']} |\n"
        f"| p50 of the time of `POST /exams` | {r['p50_ms']} ms |\n"
        f"| p95 of the time of `POST /exams` | {r['p95_ms']} ms |\n"
        f"| Calls received by the Room Booking Service | {r['room_calls']} |\n"
        f"| Of them answered with an error (500) | {r['room_errors']} ({rate:.0%}) |\n"
    )
    trail = (f"Request `{r['trail_request_id']}`:\n\n```\n" + "\n".join(r["trail"]) + "\n```\n"
             if r["trail"] else "No request succeeded after a retry in this run.\n")
    return numbers, trail


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python analyze_logs.py scheduler.log rooms.log")
    numbers, trail = to_markdown(analyze(load(sys.argv[1]), load(sys.argv[2])))
    print(numbers)
    print(trail)
