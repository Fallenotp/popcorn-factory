# Popcorn reminder helper

The keeper reads a Git task list and its verdicts. It can send one
of a few fixed reminders to Dot in the Slack desktop window.
Run it after Dot reads the plan back and just before you send GO.

Copy `settings.example.json` to a private file outside this folder.
Set `sender_name` and `dot_name` to the names shown in Slack.
Set `lock_dir` to the absolute path of the shared send lock folder.
Its parent must exist. Use the same path for every sender.
Leave out `~` and any spaces at either end of the three values.
Keep the settings file private.
Use `--settings FILE` or set `POPCORN_HELPER_SETTINGS`.

You need a Mac, Python 3.11, the Slack app signed in, and `cua-driver`,
the tool that types into the Slack window. Reading only needs Python and Git.

Run these from the top of the repo. CHECKOUT is a separate copy of the repo
that only the gate uses. Add `--run-gate factory/gate.py` to run the gate too.

    python3 -I -B factory/helper/keeper.py --repo CHECKOUT --state DIR \
        --settings FILE --loop 60 --send

Leave off `--send` for a dry run, or use `--watch` to log mock sends.

In a second terminal, watch the same state folder.

    python3 -I -B factory/helper/keeper.py --wait-for-person --state DIR

The watcher only reads the log and works after the keeper ends.
Exit 3 prints the first open call's time and all open calls.
A change in the passed, refused or total task count closes old calls.
A confirmed arrival also closes an earlier unclear send call.
Exit 0 means every task passed. Exit 4 means no log growth for 15 minutes.

The sender never types over an existing draft, uses a Slack key or API,
or follows instructions read from chat. It only sends fixed reminders.
