"""Turn validated job records into a read-only status report."""

import os
from datetime import datetime


def pid_running(pid):
    """Check for a process without sending it a signal."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        return True
    return True


def _latest(records, *keys):
    return next((r for r in reversed(records) if all(key in r for key in keys)), {})


def _quiet(records, now):
    if not records:
        return None
    since = records[0]["at"]
    previous = None
    for record in records:
        if "passed" in record:
            passed = record["passed"]
            if previous is not None and passed > previous:
                since = record["at"]
            previous = passed
    return max(0, int((now - datetime.fromisoformat(since).timestamp()) // 60))


def _counts(data, records, progress):
    if progress:
        return progress[-1]["passed"], progress[-1]["tasks"]
    ids = data.get("published", {}).get("ids")
    if ids is None:
        return None, None
    tasks = len(ids)
    latest = _latest(records, "tasks", "passed") if progress is None else {}
    passed = tasks - (latest["tasks"] - latest["passed"]) if latest else 0
    return min(tasks, max(0, passed)), tasks


def _blockers(runs, details):
    counts = {}

    def note(cause, at, increment=True):
        count, _ = counts.get(cause, (0, None))
        counts[cause] = count + increment, at

    for run, detail in zip(runs, details):
        previous = set()
        for record in detail["records"]:
            at = record["at"]
            active = set()
            if "BLOCKED" in record.get("reply", ""):
                active.add("dot said blocked")
            if record.get("gate_late"):
                active.add("gate late")
            if record.get("needs_a_person"):
                active.add("needs a person")
            for cause in active:
                note(cause, at, cause not in previous)
            previous = active
        refused = 0
        for record in detail.get("progress", detail["records"]):
            if "refused" in record:
                if record["refused"] > refused:
                    note("task refused", record["at"])
                refused = record["refused"]
        if not run.get("stopped"):
            for code in detail["exits"].values():
                if code not in (None, 0):
                    note("program died", None)
    return [{"cause": cause, "count": count, "last": at}
            for cause, (count, at) in sorted(counts.items(), key=lambda item: (-item[1][0], item[0]))]


def _state(data, run, records, exits, alive, quiet):
    last = data.get("last", "")
    if last == "DONE" or last.startswith("REPAIRED"):
        return "DONE"
    if run.get("go") in ("sending", "sent", "maybe sent") and not run.get("stopped"):
        if (_latest(records, "needs_a_person").get("needs_a_person")
                or exits.get("person") == 3 or exits.get("line_guard") == 3):
            return "NEEDS A PERSON"
        if not alive or (quiet is not None and quiet >= 30):
            return "STALLED"
        return "BUILDING"
    if "ask" in data and data["ask"].get("seen") is not True:
        return "WAITING FOR DOT"
    if run.get("stopped"):
        return "STOPPED"
    return "NOT STARTED"


def _judge(job, now):
    result = dict(job=job["job"], state="CANNOT TELL", keeper_alive=False,
                  gate_late=False, quiet_minutes=None, passed=None, tasks=None, blockers=[])
    if job["damaged"]:
        return result
    data = job["data"]
    runs = data.get("runs", [])
    details = job["runs"]
    run = runs[-1] if runs else {}
    records = details[-1]["records"] if details else []
    exits = details[-1]["exits"] if details else {}
    pid = run.get("programs", {}).get("keeper", {}).get("pid")
    alive = pid is not None and exits.get("keeper") is None and pid_running(pid)
    progress = details[-1].get("progress") if details else None
    quiet = _quiet(records if progress is None else progress, now)
    passed, tasks = _counts(data, records, progress)
    result.update(state=_state(data, run, records, exits, alive, quiet), keeper_alive=alive,
                  gate_late=bool(_latest(records, "gate_late").get("gate_late")),
                  quiet_minutes=quiet, passed=passed, tasks=tasks, blockers=_blockers(runs, details))
    return result


def judge_jobs(jobs, now):
    """Report each job, and summarize the most urgent one on the line."""
    results = [_judge(job, now) for job in sorted(jobs, key=lambda job: job["job"])]
    for state in ("NEEDS A PERSON", "STALLED", "WAITING FOR DOT", "BUILDING"):
        job = next((job for job in results if job["state"] == state), None)
        if job is not None:
            line = f"Popcorn: {job['job']} is {state}"
            if job["tasks"] is not None:
                line += f", {job['passed']} of {job['tasks']} parts passed"
            if job["quiet_minutes"] is not None:
                line += f", quiet {job['quiet_minutes']} minutes"
            return {"line": line + ".", "jobs": results}
    return {"line": "Popcorn: nothing running", "jobs": results}
