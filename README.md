# Popcorn Factory

Write a spec and tests; AI helpers implement the parts on GitHub branches, and a deterministic script (`factory/gate.py`) decides whether each part passes.

- [Interactive overview](https://fallenotp.github.io/popcorn-factory/): diagrams and a browser demo of the gate.
- [Quickstart](START-HERE.md): try the gate on your computer without accounts or AI.
- [UI mockups](https://fallenotp.github.io/popcorn-factory/app/): control-screen previews (no jobs run).

<p align="center"><img src="images/moving/how-it-builds.svg" width="420" alt="Six-step build flow: plan, restatement, parallel helper builds, deterministic gate checks, repair loop, and secondary review."></p>

## How it works

- **Spec and tests:** What you want built and the commands that prove it.
- **Dot:** OpenAI's AI agent, used here as the foreman. You talk to it in Slack; it assigns parts and its helpers push branches.
- **Helpers:** Workers scoped to specific files.
- **Gate (`factory/gate.py`):** Non-AI script that checks task scope, dependencies, integration, and test output.
- **Bot (`factory/bot/`):** Optional runner that coordinates retries, repairs, and a second-vendor review pass.

An agent claiming completion does not count; only passing checks do.

## What it does

- Splits work into scoped tasks with explicit file ownership and dependencies.
- Has Dot restate the plan before implementation starts.
- Rejects out-of-scope edits or failing tests with structured verdicts.
- Integrates passing branches onto `factory/assembled` without touching `main`.
- Supports a second-model review pass and bounded repair loops before stopping for a person.
- Can record a finished web UI for inspection.

## Fit

Good fit:

- Small tools, libraries, or pages with objective tests.
- Work that splits cleanly across files.
- Teams already using Slack, GitHub, and a Mac that can stay awake for local runs.

Poor fit:

- Unclear specs or subjective "looks good" checks.
- Trivial one-off edits.
- Users who want a hosted, one-click app.

Costs: the gate runs locally with no AI spend; Dot and any review model use your own accounts.

## Flow

<p align="center">
<img src="images/flow-1-plan.svg" width="400" alt="Plan validation and Dot restatement loop.">
<img src="images/flow-2-build.svg" width="400" alt="Helper build, gate check, and single retry flow.">
<img src="images/flow-3-check.svg" width="400" alt="Integration check, secondary review, and bounded repair loop.">
</p>

## Gate checks

<p align="center"><img src="images/the-gate.svg" width="400" alt="Five gate checks: in plan, dependencies met, file ownership respected, integration clean, tests passing."></p>

A part must pass all five: in the plan, dependencies satisfied, only owned files modified, compatible with sibling parts, and tests green.

## State and Slack setup

Source of truth stays in GitHub (specs, branches, verdicts), not chat.

<p align="center"><img src="images/moving/where-the-pieces-live.svg" width="420" alt="Slack carries the talking and GitHub holds the work. Your computer holds the bot and the gate. Slack holds your chat with Dot. GitHub is a shelf with the plan, the parts and the finished code. Dot and its helpers work on Dot's own computers."></p>

- **Manual (default):** Paste prompts into Slack yourself and run the gate locally. No extra tokens and no UI automation.
- **API / CLI (optional, not included):** If your workspace allows it, wire nudges or status updates through an authorized Slack app, webhook, or CLI using explicit scopes. You supply that part.
- **UI driving (`factory/bot/` and `factory/helper/`, experimental):** Uses `cua-driver` with the Slack desktop app or a Linux test browser. Nothing types unless you set up the bot, or start the reminder with `--send`. Only for local experiments. See [`factory/bot/EXPERIMENTAL.md`](factory/bot/EXPERIMENTAL.md).

| Entry point | Status |
|---|---|
| Slack + manual/Dot | Working |
| CLI controls (`factory/bot/kit/popcorn_door.py`) | Working, once the bot is set up |
| Orca | Working, once the bot is set up |
| Any Git-pushing agent | Compatible with the gate; only Dot has been tried, and startup still assumes Dot |
| Terminal chat with Dot | Planned |
| MCP server | Planned |

---

## Setup

Requirements:

- Fork of this repo. A fork is public, so keep anything private out of it.
- Dot in Slack with read/push access to your fork.
- Python 3.11+ and Git.
- Optional: Slack on a Mac or the [Linux browser helper](factory/helper/README.md) (experimental bot/reminders only), plus a second-vendor review CLI.

### Modes

- **Manual:** Send the prompts yourself and run `factory/gate.py`.
- **Bot:** Adds automated waiting, repairs, and review. Supply your own review command and private config (see [`factory/bot/README.md`](factory/bot/README.md)).

### Smoke test (tempconv)

1. Fork, clone, and open the working branch:

   ```bash
   git switch -c factory/popcorn-line
   git push -u origin factory/popcorn-line
   ```

2. Push an intentionally incomplete part branch:

   ```bash
   git switch -c dot/tc-convert
   echo "# not done yet" > factory/builds/tempconv/tempconv/convert.py
   git add -A
   git commit -m "Try part one"
   git push origin dot/tc-convert
   git switch factory/popcorn-line
   ```

3. Run the gate and inspect the verdict:

   ```bash
   python3 factory/gate.py poll --repo .
   git pull
   cat factory/verdicts/tc-convert.json
   ```

Expected result: `REFUSED`. [Clean up the practice task](START-HERE.md#3-have-dot-build-something) before real runs. The full workflow is in [`factory/HOW-TO-USE-POPCORN.md`](factory/HOW-TO-USE-POPCORN.md).

## Task format

Specs and pre-written tests live under a build folder (`SPEC.md`, `tests/`); tasks live in [`factory/tasks.json`](factory/tasks.json):

```json
{
  "id": "tc-convert",
  "title": "Convert Celsius and Fahrenheit",
  "needs": [],
  "files": ["factory/builds/tempconv/tempconv/convert.py"],
  "done": "the command that proves it works"
}
```

## Verdicts

| Verdict | Meaning |
|---|---|
| `PASSED` | All checks passed. |
| `REFUSED` | Failed a check; helper can fix and re-push. |
| `PARKED` | Two different tries failed; needs human intervention. |

Gate rules are read from the line branch, not helper branches.

## Caveats

- Tests define the ceiling; verify outputs yourself.
- `factory/gate.py` executes helper code locally. On macOS the internet is blocked during tests, but this is not full sandboxing. Only allow trusted agents.
- The gate only judges while it is running.
- Keep secrets and sensitive data out of `SPEC.md` and task branches.
- Prompting Dot to wait for GO is advisory, not enforced.

## Layout

- [`factory/HOW-TO-USE-POPCORN.md`](factory/HOW-TO-USE-POPCORN.md): end-to-end guide
- [`factory/README.md`](factory/README.md): Dot instructions
- [`factory/AGENTS.md`](factory/AGENTS.md): helper rules
- [`factory/gate.py`](factory/gate.py): gate implementation
- [`factory/helper/`](factory/helper/README.md): reminders and alarms
- [`factory/bot/`](factory/bot/README.md): bot runner
- [`factory/builds/`](factory/builds): build targets
- [`PLAYBOOK.md`](PLAYBOOK.md): multi-agent notes

## Licence

[MIT](LICENSE). You can use it, change it and share it. Keep the licence note with it.

Two things keep their own licences: the popcorn photos on the web page (credits are at the bottom of [the page](https://fallenotp.github.io/popcorn-factory/)) and the Jost font ([its licence](docs/pictures/Jost-OFL.txt)).
