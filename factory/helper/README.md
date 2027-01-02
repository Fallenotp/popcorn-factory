# Popcorn reminder helper

The keeper reads a Git task list and its verdicts. It can send one
of a few fixed reminders to Dot in Slack.
Run it after Dot reads the plan back and just before you send GO.

Copy `settings.example.json` to a private file outside this folder.
Set `sender_name` and `dot_name` to the names shown in Slack.
Set `lock_dir` to the absolute path of the shared send lock folder.
Its parent must exist. Use the same path for every sender.
Leave out `~` and any spaces at either end of the three values.
Keep the settings file private.
Use `--settings FILE` or set `POPCORN_HELPER_SETTINGS`.

Reading Git state needs Python 3.11 and Git. Slack typing is experimental.
Use the desktop driver on a Mac or the Linux browser helper in this folder.
Both need a signed-in test workspace.

For Linux, install `popcorn-screen.service` and `popcorn-chrome.service`
from `factory/`. Use a private environment file as named in the Chrome unit.
Set `POPCORN_RELEASE` to the absolute `factory/` directory. Set
`POPCORN_CHROME_BIN`, `POPCORN_CHROME_PROFILE`, `POPCORN_CHROME_SOCKET`,
`POPCORN_SLACK_WORKSPACE_URL` and `POPCORN_HELPER_SETTINGS` for the service.
Keep the profile, socket and settings outside the checkout.

Run `factory/door.sh` with the same release and socket, a private
`POPCORN_HOME`, and the project's own `GIT_SSH_COMMAND`. The launcher
puts `bin/cua-driver` on the path. Set `PYTHON` to the absolute path of Python 3.11
if the system Python is older. Check the message box before sending.

Run these from the top of the repo. CHECKOUT is a separate copy of the repo
that only the gate uses. Add `--run-gate factory/gate.py` to run the gate too.

    python3 -I -B factory/helper/keeper.py --repo CHECKOUT --state DIR \
        --settings FILE --loop 60 --send

Leave off `--send` for a dry run, or use `--watch` to log mock sends.

After Dot's first answer the keeper looks again every 5 minutes, reading only,
for an answer with the same code that says BLOCKED. It logs that answer once.

In a second terminal, watch the same state folder.

    python3 -I -B factory/helper/keeper.py --wait-for-person --state DIR

The watcher only reads the log and works after the keeper ends.
Exit 3 prints the first open call's time and all open calls.
A change in the passed, refused or total task count closes old calls.
A confirmed arrival also closes an earlier unclear send call.
Exit 0 means every task passed. Exit 4 means no log growth for 15 minutes.

The sender never types over an existing draft, uses a Slack key or API,
or follows instructions read from chat. It only sends fixed reminders.
