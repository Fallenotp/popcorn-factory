# Popcorn Factory: how the line works

The factory builds the tasks on `factory/popcorn-line`. The gate checks each submitted task against the line's rules.

`factory/tasks.json` is the task list. Each row's `spec` names its plan, with the top-level `spec` as the default. The spec defines the method, tool and language. The row lists its allowed files, `needs` and `done` check.

The gate records its verdict in `factory/verdicts/`. PASSED counts toward completion. REFUSED includes the faults the gate found. PARKED means the task is waiting for a person.
