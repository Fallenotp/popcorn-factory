# Runner

One job: start the next step, until the whole plan is built.

- Reads: the door's `status`, `plans/QUEUE.txt`, and the whole plan.
- Does: runs the bot on the next job; when the list is used up, has the bot plan the next piece.
- Leaves: `runner.log` and one log for each bot turn, in its state folder.
- Rules it keeps: `CONTRACT.md`.

It runs straight from this clone. It needs a Popcorn home that already works (`factory/door.sh status` answers), the `claude` program signed in, and the whole plan in a folder:

    python3 factory/runner/popcorn_runner.py --home HOME --state STATE --etc ETC --name PROJECT --plan PLAN --claude CLAUDE --python PYTHON

`ETC/PROJECT-new-jobs-ok` must exist before it may send anything to Dot. `ETC/OFF` stops it. `popcorn-runner.service` is the same command as a Linux service.
