# Popcorn Factory bot

The bot takes one plan from start to DONE: it checks the plan, publishes it, asks Dot to read it back, says GO, waits, gets the finished code reviewed, films a finished page, and orders its own repair when the review finds a fault.

| Folder | What it is |
|---|---|
| `kit/popcorn_door.py` | The bot's one command. Run it with `--help` for the steps |
| `kit/popcorn_guard.py` | Stops the bot from doing anything except that command and writing plans |
| `kit/limits/` | The time and retry limits, and the check that every task has a proof |
| `kit/board/` | The job reader and the card on the owner's board |
| `template/` | The bot's own instructions, with blanks for the paths |
| `video/` | Films a finished page and checks what the buttons show |
| `in/`, `slack/` | Links to the line's own scripts, used by the tests |

## Test it

```
python3.11 -B factory/bot/run-tests.py
cd factory/bot/kit/board && python3.11 -B -m unittest test_popcorn_card
```

## What is not here

- `bot_guard.py`, the general guard for the owner's bots. It is tied to the owner's Mac. `popcorn_guard.py` and `test_popcorn_guard.py` need it, so the guard tests fail in a fresh clone. Put a copy at `factory/bot/in/bot_guard.py` to run them.
- The review command (`grokctl` in the settings). It asks an AI from another company to check the finished code. Point the setting at your own command that takes the same options.
- The live settings (`popcorn.json`). `kit/popcorn_door.py` names every key it needs in `KEYS`.
- Passwords and keys. The bot has none.

The branch `factory/popcorn-line` and the phrase "Popcorn factory line" keep their old spelling, because the programs look for those exact words.
