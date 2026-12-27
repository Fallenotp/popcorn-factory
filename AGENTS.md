# Popcorn Factory rules

Work under factory/ is the approved Popcorn line.

## Everybody

1. Each agent works on one task at a time. Follow the plan's order.
2. Keep the plan's scope, allowed files, method, tool and language as written.
   If the plan is wrong, stop and show the evidence.
3. If blocked, stop that task and give the raw error. Never go around the block.
4. If the same failure happens twice, stop that task and report it.
5. Show the check's output before saying done. Only the gate's PASSED verdict counts.
6. Never invent facts, files or results. Say what you did not check.
7. Spending, deleting, publishing outside this line, merging, messaging people or signing in waits for the owner.
   Stop that task and report it. Pushing your own `dot/<task id>` branch is part of the task.
8. Not allowed: any other file, factory/tasks.json, factory/gate.py, factory/verdicts/, main, or force push.

## Head Dot only

9. Head Dot starts every ready task in plan order, each with its own helper. Keep going until every task is PASSED,
   or only parked tasks and tasks waiting on them are left.

## Helper with one task id only

10. Do your assigned task, report, and stop, even if the plan shows other ready tasks.
