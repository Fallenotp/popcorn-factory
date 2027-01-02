# How a plan moves through Popcorn

| Step | Who | Reads | Leaves |
|---|---|---|---|
| 1. Cut | `factory/planner/` and the bot | the project's whole plan | `plans/MAP.json`: every section under a job, the owner, or not software |
| 2. Fill gaps | the bot | the plan, then the web | an answer and its source in `MAP.json` |
| 3. Write one job | the bot | the map | `plans/JOB/`, and its name in `plans/QUEUE.txt` once the check says PLAN OK |
| 4. Build | Dot | the job on `factory/popcorn-line` | a `dot/` branch |
| 5. Test | `factory/tester/` | that branch | a verdict in `factory/verdicts/` |
| 6. Review | another company's AI | the finished code | PASS, or a repair job |

After step 6 it goes back to step 2 for the next job. `plans/` is in the project's private Popcorn home, not in this repo.

Finished means the runner's log says `the whole plan is built`. It never says that while a section has no place on the map or something waits for the owner.

Human check: read `owner` and `not_software` in `MAP.json`. Those are the parts nobody will build.
