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
The checkouts are the `POPCORN_PROJECTS` setting; see below.
Check the helper and shared lock paths against your [browser setup](../helper/README.md).
The installer expects a keeper directory without `slack_window.py`.
Stage the files listed in `release.sha256` and the manifest in
`/opt/popcorn-watch/`. Take `keeper.py` and `popcorn_settings.py` from
`factory/helper/`. Keep logs and private settings outside Git.

## Read the tester's sign of life

On Popcorn's server, make a key that only this job uses, with no passphrase, at
`/home/popcorn/.ssh/tester-alive`. Put the tester's checked host key in
`/home/popcorn/.ssh/tester_known_hosts`. Folder `.ssh` and key belong to
`popcorn`: folder mode 0700, key mode 0600. `tester_known_hosts` also belongs to
`popcorn`, mode 0600.

On the tester, make an account `popcornread` with shell `/bin/sh`, home
`/var/lib/popcornread` and no password. Its `.ssh/authorized_keys` gets one line:
`restrict,from="POPCORN_HOST",command="/usr/bin/sudo -n -u popcorn /usr/bin/cat /var/lib/popcorn/alive.json"`,
then a space and the public key. Replace `POPCORN_HOST` with Popcorn's
server address. Home, `.ssh` and the file belong to `root`
with group `popcornread`: folders 0750, file 0640. The account cannot change them.

`/etc/sudoers.d/popcornread` (root, mode 0440) holds only this line:
`popcornread ALL=(popcorn) NOPASSWD: /usr/bin/cat /var/lib/popcorn/alive.json`

On Popcorn's server, make the folder
`/etc/systemd/system/popcorn-watch.service.d`, copy `alive-key.conf.example`
there as `alive-key.conf`, replace the word `TESTER_HOST` with the tester's
address, and run `systemctl daemon-reload`.

To test it, ask for another file with the key. Only the note must come back.

## Tell Dot when the tester stops answering

`popcorn-alarm.timer` runs `dot_alarm.py` every five minutes. When the watch
has said twice in a row that the tester has been quiet, it types one fixed sentence into the
Slack chat with Dot, once per outage. It uses the keeper's window sender and
shared lock, and never types again when it cannot tell whether a send went.
It only reads the watch's line and keeps its own count and lock.

Install `dot_alarm.py` in `/opt/popcorn-watch/` and the two units in
`/etc/systemd/system/`. It is off until `/opt/popcorn-watch/dot-alarm.on`
exists. Remove that file to switch it off.

## Add a third project

Without `POPCORN_PROJECTS` the watch reads the two default projects. A bad
setting makes it say `BROKEN The project setting is wrong`. The row name must
equal the `third` name in the setting. To add the project, away from 00:02 UTC:

1. Stop `popcorn-watch.timer`.
2. Copy the new code and `release.sha256`, keeping owner and mode.
3. Add the tester's row.
4. Wait until the tester's own note on the tester lists all three, each with a
   last good look.
5. Install `projects.conf.example` as `projects.conf`, mode 0644, in
   `popcorn-watch.service.d` and `popcorn-daily.service.d`, then run
   `systemctl daemon-reload`.
6. Start `popcorn-watch.service` once and read its line. If it says BROKEN, do
   the undo.
7. Start the timer.

Undo, away from 00:02 UTC: stop the timer, remove the tester's row and both
`projects.conf` files, run `systemctl daemon-reload`, wait until the tester's
own note lists two projects, start the watch once, then start the timer.
