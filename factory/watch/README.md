# Check the tester from Popcorn's server

Read `/var/lib/popcorn-watch/tester-now.txt` and check its timestamp.
The watch runs every five minutes. Without a heartbeat from the tester,
`QUIET` means only that no part awaits a verdict. The tester could be offline.
After the first heartbeat, a missing or stale one counts as `BROKEN`.
Check the tester directly and read `journalctl -u popcorn-watch.service`.
Two consecutive failures raise one alarm in the journal.

At 00:02 UTC, check `report.json` in the same directory for the last 24 hours.
The daily job prefers local logs to matching published verdicts. It writes at
most one order per UTC day under `repairs/`. Orders stay on this server.
The keeper uses the link to `slack_window.py` for Dot reminders.

Run `bash factory/watch/verify.sh` from the repository root with Python 3.11,
pytest, Git, Ruff and ShellCheck. The tests use a simulated sender.

Use `install.sh` only for a fresh installation with the example layout.
Match both checkouts in `tester_watch.py` to the service write paths.
Check the helper and shared lock paths against your [browser setup](../helper/README.md).
The installer expects a keeper directory without `slack_window.py`.
Stage the files listed in `release.sha256` and the manifest in
`/opt/popcorn-watch/`. Take `keeper.py` and `popcorn_settings.py` from
`factory/helper/`. Keep logs and private settings outside Git.
