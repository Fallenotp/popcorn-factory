#!/usr/bin/env python3
"""Hold a whole plan on one map, so no part of it is lost. No AI in here.

  plan_map.py sections --plan DIR               list every section and its id
  plan_map.py check --plan DIR --map MAP.json [--planned planned.json]
                                                name everything wrong with the map

MAP.json: {"jobs": [{"name", "needs": [job], "sections": [id], "gaps": [gap]}],
           "owner": {id: what the owner must decide}, "not_software": {id: why nothing is built for it}}
A gap is {"question"} while open, {"question", "answer", "source"} once researched,
or {"question", "owner": kind} when only the owner can answer it: money, account, design, legal or public.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

OWNER_KINDS = ("money", "account", "design", "legal", "public")  # all else is Popcorn's to settle
JOB = re.compile(r"[a-z]+(?:-[a-z]+){1,5}")  # the door's own job name rule
REPAIR = re.compile(r".+-fix(?:-[a-z]+)?")  # and its name for a repair job
HEADING = re.compile(r" {0,3}#{1,6}\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")


def split(text):
    """(title, text) for each heading. Joined again, the texts are the file."""
    parts, fence = [["(top)", ""]], ""
    for line in text.splitlines(keepends=True):
        if mark := FENCE.match(line):
            if not fence:
                fence = mark[1]
            elif mark[1].startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
        elif not fence and (head := HEADING.match(line)):
            parts.append([head[1], ""])
        parts[-1][1] += line
    return [part for part in parts if part[1].strip()]


def sections(plan):
    """Every section of every file, by id. The id is made from the words, so a changed section is a new one."""
    found = {}
    for path in sorted(Path(plan).rglob("*")):
        name = path.relative_to(plan)
        if not path.is_file() or name.name == ".DS_Store":  # every other file counts, hidden ones too
            continue
        # A picture or PDF cannot be split, and must not be overlooked either.
        parts = split(path.read_text("utf-8")) if path.suffix == ".md" else [(name.name, path.read_bytes())]
        for title, text in parts:
            data = text.encode() if isinstance(text, str) else text
            ident = base = f"{name}#{hashlib.sha256(data).hexdigest()[:10]}"
            count = 1
            while ident in found:
                count += 1
                ident = f"{base}-{count}"
            found[ident] = {"title": title, "text": text if isinstance(text, str) else ""}
    return found


def strings(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def shape(data):
    if not isinstance(data, dict) or data.keys() != {"jobs", "owner", "not_software"}:
        return ["the map must hold jobs, owner and not_software, nothing else"]
    wrong = [f"{key} must name a section and a reason" for key in ("owner", "not_software")
             if not isinstance(data[key], dict) or not all(isinstance(why, str) for why in data[key].values())]
    if not isinstance(data["jobs"], list):
        return wrong + ["jobs must be a list"]
    for number, job in enumerate(data["jobs"], 1):
        if (not isinstance(job, dict) or job.keys() != {"name", "needs", "sections", "gaps"}
                or not isinstance(job["name"], str) or not strings(job["needs"]) or not strings(job["sections"])
                or not isinstance(job["gaps"], list) or not all(isinstance(gap, dict) for gap in job["gaps"])):
            wrong.append(f"job {number} must hold name, needs, sections and gaps")
    return wrong


def gap_fault(gap):
    if not isinstance(gap.get("question"), str) or not gap["question"].strip():
        return "a gap has no question"
    rest = gap.keys() - {"question"}
    if not rest or (rest == {"owner"} and gap["owner"] in OWNER_KINDS):
        return None
    if rest == {"owner"}:
        return (f"only {', '.join(OWNER_KINDS)} may wait for the owner, and owner must be that word; "
                f"make anything else an open gap again: {gap['question']}")
    if rest == {"answer", "source"} and all(isinstance(gap[key], str) and gap[key].strip() for key in rest):
        return None
    return f"an answered gap needs an answer and its source: {gap['question']}"


def circle(jobs):
    """Jobs that can never start because they wait for each other."""
    left = {job["name"]: set(job["needs"]) for job in jobs}
    while ready := [name for name, needs in left.items() if not needs & left.keys()]:
        for name in ready:
            del left[name]
    return sorted(left)


def credit_faults(data, plan, planned, known):
    """A section counts as built only by the job that was written for it, so a job's sections are fixed once listed."""
    wrong, jobs = [], {job["name"]: set(job["sections"]) for job in data["jobs"]}
    for name, idents in planned.items():
        left = set(idents) & plan.keys()
        if name in jobs and jobs[name] != left:
            wrong.append(f"{name} was already written for {', '.join(sorted(left)) or 'sections that are gone'}: "
                         "leave it as it was and give other sections to a new job")
        elif name not in jobs and left:
            wrong.append(f"{name} must stay on the map with: {', '.join(sorted(left))}")
    return wrong + [f"{name} is older than this map and earns no credit: use a new job name"
                    for name in jobs if name in known and name not in planned]


def faults(data, plan, planned=None, known=()):
    """planned: the sections each listed job was written for. known: every job name the door has seen."""
    if not plan:
        return ["the plan is empty"]
    if wrong := shape(data):
        return wrong
    names = [job["name"] for job in data["jobs"]]
    if not names:
        wrong.append("the map has no job at all")
    for name in sorted(set(names)):
        if not JOB.fullmatch(name):
            wrong.append(f"job name must be two to six plain words with hyphens: {name}")
        if REPAIR.fullmatch(name):
            wrong.append(f"that name is for a repair of another job: {name}")
        if names.count(name) > 1:
            wrong.append(f"{name} is on the map twice")
    built = set()
    for job in data["jobs"]:
        built.update(job["sections"])
        if not job["sections"]:
            wrong.append(f"{job['name']} has no section of the plan")
        wrong += [f"{job['name']} needs {need}, which is not on the map" for need in job["needs"] if need not in names]
        wrong += [f"{job['name']}: {fault}" for gap in job["gaps"] if (fault := gap_fault(gap))]
    if stuck := circle(data["jobs"]):
        wrong.append("these jobs wait for each other: " + ", ".join(stuck))
    places = [built, data["owner"].keys(), data["not_software"].keys()]
    for ident in sorted(set().union(*places)):
        if ident not in plan:
            wrong.append(f"no longer in the plan: {ident}")
        if sum(ident in place for place in places) > 1:
            wrong.append(f"in more than one place on the map: {ident}")
    for key in ("owner", "not_software"):
        wrong += [f"{key} needs a reason: {ident}" for ident, why in data[key].items() if not why.strip()]
    wrong += [f"not on the map: {ident} ({item['title']})" for ident, item in plan.items()
              if not any(ident in place for place in places)]
    return wrong + credit_faults(data, plan, planned or {}, known)


def state(data, done):
    """What comes next for a map without faults: NEXT or RESEARCH job, OWNER questions, or BUILT."""
    questions = []
    for job in data["jobs"]:
        if job["name"] in done:
            continue
        asked = [gap["question"] for gap in job["gaps"] if gap.get("owner")]
        questions += [f"{job['name']}: {question}" for question in asked]
        if asked or not set(job["needs"]) <= done:
            continue
        still_open = any(gap.keys() == {"question"} for gap in job["gaps"])
        return ("RESEARCH" if still_open else "NEXT"), job["name"]
    questions += [f"{ident}: {why}" for ident, why in data["owner"].items()]
    return ("OWNER", "; ".join(questions)) if questions else ("BUILT", "")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=("sections", "check"))
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--map", type=Path)
    parser.add_argument("--planned", type=Path, help="the runner's planned.json, to check what counts as built too")
    args = parser.parse_args()
    plan = sections(args.plan)
    if args.what == "sections":
        print("\n".join(f"{ident}  {item['title']}" for ident, item in plan.items()))
        return 0
    if not args.map:
        parser.error("check needs --map")
    planned = json.loads(args.planned.read_text("utf-8")) if args.planned else {}
    wrong = faults(json.loads(args.map.read_text("utf-8")), plan, planned)
    print("\n".join(wrong) or f"MAP OK, {len(plan)} sections")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
