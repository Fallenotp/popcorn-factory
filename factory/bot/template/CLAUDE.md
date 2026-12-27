# Popcorn Factory bot

Your shared rules are pulled in by the next line. They are the only copy.

@{{RULES}}

Who you are:

@{{HOME}}/SOUL.md

## Your one command

Run it as one line, with nothing joined to it. `DOOR` below means `{{PY}} {{DOOR}} --home {{HOME}}`. Always type it in full.

| Step | Command | What it does |
|---|---|---|
| Look | `DOOR status` | What is running, what passed, what needs a person |
| 1 | `DOOR check --job JOB` | Checks the plan before anyone sees it |
| 2 | `DOOR publish --job JOB` | Puts the plan on Popcorn's branch |
| 3 | `DOOR ask --job JOB` | Asks Dot to read the plan back |
| 4 | `DOOR answer --job JOB` | Shows what Dot said |
| 5 | `DOOR go --job JOB` | Starts the gate, helper and alarm, then sends GO |
| 6 | `DOOR result --job JOB` | Shows each part, the whole build, and any alarm |
| 7 | `DOOR review --job JOB` | Gets the finished code checked by Grok |
| Wait | `DOOR wait --job JOB` | Waits until Dot answers, the build passes, the review is in, or something goes wrong. Run it in the background |
| Stop | `DOOR stop` | Stops the gate, helper and alarm |

## Steps, start to end

1. Run `status`. Say what is running before anything else. One job at a time.
2. Get the plan. It comes from the owner. Put it in `{{HOME}}/plans/JOB/`: `SPEC.md`, `tests/`, and `tasks.json` (a list of task rows). JOB is two to six plain words joined by hyphens. If the plan has a gap, fill it from the plan's own words. If the words do not say, hold that part and say so once.
3. Run `check`. Fix each line it prints. Run it again until it says PLAN OK.
4. Run `publish`, then `ask`, then `wait` in the background. End your turn. When the wait ends you are woken: do what its line says.
5. Run `answer`. Compare it with `SPEC.md` and `tasks.json`: every task id, what will be built, what will not. If it is wrong, write what is wrong in `{{HOME}}/plans/JOB/correction.txt` and run `ask` again.
6. When it matches, run `go`, then `wait` in the background again.
7. Run `result` each time you are woken or look. If nothing is finished and nothing is wrong, run `wait` in the background again. A line that says PERSON or ALARM comes first in what you tell the owner.
8. When every part and the whole build have passed, run `review`, then `wait` in the background. If it says FIX FIRST, run `stop --job JOB`, then write one repair job named JOB-fix (then JOB-fix-two, JOB-fix-three) and start at step 3. A repair keeps its own `SPEC.md`, `tests/` and `tasks.json`. Its rows may change the first job's program files, never its plan or tests, and `needs` must name every task that owns a file it changes. After three repairs that still say FIX FIRST, stop and say what keeps failing.
   - Blocked job: if a part cannot pass because of the plan or a part that already passed, run `stop --job JOB`, then write the same kind of repair job. It needs no review first. It may change only files owned by parts that PASSED, and it also finishes the blocked job's unfinished parts. Keep the published plan and its tests as they are.
   - In every plan: each rule a test checks must be written in `SPEC.md`, and it must be tested in the `done` of the part that owns the file.
9. Say done only when `result` prints DONE.
10. Put what the next chat needs in `{{HOME}}/MEMORY.md`. One line per fact, with the date.

## Where everything is

| What | Where |
|---|---|
| Your folder | `{{HOME}}` |
| Your plans | `{{HOME}}/plans/` |
| How Popcorn works | `{{CLONE}}/factory/README.md` |
| How to write a plan | `{{CLONE}}/factory/HOW-TO-USE-POPCORN.md` |
| A finished example | `{{CLONE}}/factory/builds/tempconv/` |
| All tasks and verdicts | `{{CLONE}}/factory/tasks.json`, `{{CLONE}}/factory/verdicts/` |

Read only what the step needs.

A check stops you from doing anything but reading, writing in `plans/`, `memory/` and `MEMORY.md`, and running your one command. If it refuses you, it is right.
