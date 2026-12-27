# Bot Runner (`factory/bot/`)

Coordinates retries, integration checks, and optional review passes around `factory/gate.py`.

## Architecture

- **Core gate (`factory/gate.py`):** Deterministic checks and Git branch assembly. Works standalone.
- **Controls (`kit/popcorn_door.py`):** The bot's one command. It checks and publishes a plan, asks Dot, starts the build, shows status, runs the review, and stops. Run it with `--help` for the steps.
- **Guard (`kit/popcorn_guard.py`):** Limits the bot to that command and to writing plans.
- **UI driver (`cua-driver`):** Experimental. The bot types into the Slack app with it. See [`EXPERIMENTAL.md`](EXPERIMENTAL.md).
- **Other folders:** `kit/limits/` holds time and retry limits, `kit/board/` reads jobs for a status card, `template/` holds the bot's instructions, `video/` films a finished page, and `in/` and `slack/` link to scripts the tests use.

## Local / external prerequisites

Before enabling the bot loop, supply three items outside this repo:

1. **Review command:** A CLI invocation for your second-vendor check (`grokctl` in the settings). It must take the same options.
2. **Guard policy:** Your allow/deny rules for bot actions, as `in/bot_guard.py`. The guard tests fail in a fresh clone until it is there.
3. **Config file:** Workspace and repo paths, as `popcorn.json`. `kit/popcorn_door.py` names every key in `KEYS`. Keep secrets out of Git.

## Test it

```
python3.11 -B factory/bot/run-tests.py
cd factory/bot/kit/board && python3.11 -B -m unittest test_popcorn_card
```

The branch `factory/popcorn-line` and the phrase "Popcorn factory line" keep their old spelling, because the programs look for those exact words.
