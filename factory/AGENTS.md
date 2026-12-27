# Rules for helpers on the Popcorn Factory line

You were given one task id. Everything you need is in this repo on the branch `factory/popcorn-line`.

1. Read get_rules, then get_plan, if you have them. If either call fails or is unavailable, read AGENTS.md at the repo root. Say in your report which one you read.
2. Do your assigned task, report, and stop, even if get_plan shows other ready tasks. Read `factory/tasks.json`. Find your task id. Read the file named in `spec`.
3. Start from the newest `factory/popcorn-line`. Make a branch named exactly `dot/<your task id>`.
4. Keep the plan's scope, allowed files, method, tool and language as written. Change only the files listed under `files` for your task.
5. Run your task's `done` command from the repo root. It must exit 0.
6. Push your branch. Do not merge it, do not open a pull request, do not push to `factory/popcorn-line`.
7. A script on the owner's Mac (`factory/gate.py`) judges your pushed branch within about five minutes. Read `factory/verdicts/<your task id>.json` on `factory/popcorn-line`.
   - `PASSED`: your work is on the line. You are finished. Report the commit.
   - `REFUSED`: read `faults`, fix exactly those on the same branch, rebase on the newest line, and push again. If the task is PARKED, stop and report that it is waiting for a person.
8. `needs` lists tasks that must pass before yours. If one has not passed, wait and check again; do not build it yourself.
9. Never edit anything under `factory/` except your task's own files. The gate reads its rules from the line branch, so changing them on your branch does nothing but get you refused.
10. If the plan is wrong or you cannot finish, do not improvise. Write what is wrong and the evidence in your report to the head Dot and stop that task.
11. A finished run, a saved checkpoint or your own "done" does not count. Only a PASSED verdict counts.
12. Work only inside your own clone of this repo. Make that clone in a new folder from `mktemp -d`, on the computer's own disk, not on an external drive. Never search a whole drive or a home folder for a tool or a file. If the task does not name a path you need, stop and say which path is missing in your report; do not go looking.
