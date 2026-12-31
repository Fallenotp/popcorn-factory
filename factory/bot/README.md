# Bot Runner (`factory/bot/`)

Coordinates retries, integration checks, and optional review passes around `factory/gate.py`.

## Architecture

- **Core gate (`factory/gate.py`):** Deterministic checks and Git branch assembly. Works standalone.
- **Controls (`kit/popcorn_door.py`):** The bot's one command. It checks and publishes a plan, asks Dot, starts the build, shows status, runs the review, and stops. Run it with `--help` for the steps.
- **Guard (`kit/popcorn_guard.py`):** Limits the bot to that command and to writing plans. The shared guard lives in `tools/bot_guard.py`.
- **UI driver (`cua-driver`):** Experimental. The bot types into the Slack app with it. See [`EXPERIMENTAL.md`](EXPERIMENTAL.md).
- **Other folders:** `kit/limits/` holds time and retry limits, `kit/board/` reads jobs for a status card, `template/` holds the bot's instructions, `video/` films a finished page, and `in/` and `slack/` link to scripts the tests use.

## Local / external prerequisites

Before enabling the bot loop, supply two items outside this repo:

1. **Review command:** A CLI invocation for your second-vendor check (`grokctl` in the settings). It must take the same options.
2. **Config file:** Workspace and repo paths, as `popcorn.json`. `kit/popcorn_door.py` names every key in `KEYS`. Keep secrets out of Git.

## Choose one sender

Use the Door in `kit/` for the server. Set `remote_only` to `true` to let the remote tester judge the work. Leave out `gate_after` in that mode. To accept signed assembly results on the line, also set `line_only_assembly` to `true` and supply `signers`.

For the separate Mac sender, apply `git apply factory/bot/mac-sender.patch` from the root of a fresh copy. This replaces the server Door and its tests. Run `python3.11 -B -m unittest discover -s factory/bot/kit -k test_sender`. The patch alone does not turn off sending. The Mac requires a positive `sender_generation` and a matching private `state/sender-control.json` with the same `generation` and `"mode": "held"`. Wait for status to say `Mac sender held` before starting another sender. If the hold is unconfirmed, check for active workers, pending sends or an unresolved wake.

## Test it

```
python3.11 -B factory/bot/run-tests.py
cd factory/bot/kit/board && python3.11 -B -m unittest test_popcorn_card
```

The branch `factory/popcorn-line` and the phrase "Popcorn factory line" keep their old spelling, because the programs look for those exact words.
