# Popcorn Factory

How head Dot and its six agents build software from a plan in this repo, with a script that holds them to the plan.

## The idea

The six agents cannot see what head Dot knows. So nothing important is passed by chat. The plan, the task list and the checks live here, on the branch `factory/popcorn-line`. Head Dot only tells each agent where to look.

| File | What it is |
|---|---|
| `factory/PLAN.md` | How work on the line proceeds |
| `factory/tasks.json` | The task list: id, the only files that task may touch, its done check, what it waits for |
| `factory/AGENTS.md` | The rules for a helper with one task id |
| `factory/gate.py` | The script that judges each pushed branch. No AI in it |
| `factory/verdicts/` | One file per task: PASSED or REFUSED, with the reasons |

## What head Dot does

1. Read get_rules, then get_plan, if you have them. If either call fails or is unavailable, read AGENTS.md at the repo root. Say in your report which one you read.
2. Read `factory/tasks.json` on `factory/popcorn-line`.
3. When the start message asks you to read the plan back, do that before you start any helper. Say in the same chat, in one message, the task ids you will start, what will be built, and what you will not build. Take it from `factory/tasks.json` and the spec files, not from memory. Then wait. Start only when the owner answers GO in that chat. A reminder is not a GO. If the owner corrects you, read the plan back again.
4. Start every ready task in task-list order, each with its own helper. A ready task has all its `needs` passed and has no PASSED, REFUSED or PARKED verdict. Give each helper exactly this message:

   > Repo `<owner>/<repo>`, branch `factory/popcorn-line`. Read get_rules, then get_plan, if you have them. If either call fails or is unavailable, read AGENTS.md at the repo root. Say in your report which one you read. Read `factory/AGENTS.md` and follow it. Your task id is `<id>`. Keep the plan's scope, allowed files, method, tool and language as written. Do your assigned task, report, and stop, even if get_plan shows other ready tasks.

5. Check `factory/verdicts/` when an agent reports or on your next wake. Start the tasks that have become ready. Give the same agent the same task id again with the REFUSED verdict file's path. Leave PARKED tasks waiting for a person.
6. Keep going until every task is PASSED, or only parked tasks and tasks waiting on them are left. The build is finished when every task in `tasks.json` has a PASSED verdict.
7. Head Dot does not edit `tasks.json`, `gate.py` or a verdict. A change to the plan is the owner's or the planning agent's, through a normal reviewed change to the line branch.

## What the gate refuses

- a branch for a task that is not on the list
- a file outside the task's `files`
- a task whose `needs` have not passed
- a done check that fails, or a branch that does not merge cleanly

A refused branch is not merged. The rules are read from the line branch, so an agent cannot loosen them from its own branch.

## Run it by hand

```
python3 factory/gate.py poll --repo <a clone of this repo>
python3 -m unittest factory/test_gate.py
```
