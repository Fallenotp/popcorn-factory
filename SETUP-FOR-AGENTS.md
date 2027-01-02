# Set up Popcorn: instructions for the user's AI

You are setting up Popcorn for a person who does not program. Do every step in order. Each step ends with a **Check**. Do not start the next step until the check shows what it says here.

## Rules you must follow

1. Never say a step works unless you ran its check and saw the result. Show the person that result.
2. If a check fails twice, stop. Give the exact error. Do not work around it, and do not change Popcorn's code or tests to get past it.
3. Only the person signs in, pays, accepts terms, and makes accounts. Open the page, tell them what to press, and wait. Never ask for a password or key in chat.
4. Never put a key, password, private address or the person's plan in this repo or a fork of it. Both are public.
5. Popcorn is set up when step 9 passes, and not before.

## What the person must have

- A private GitHub repo for the thing they want built. Below it is called PROJECT. Use its name in small letters for every file, folder and service here. The name must start with a letter or digit, may hold only letters, digits, `-` and `_`, and may not be `id`, `popcorn`, `archive` or `example-archive`: the tester refuses those.
- Their whole plan, as `.md` files. Pictures and PDFs may sit beside them.
- Dot in a Slack workspace, able to read and push to PROJECT.
- Claude, and Grok for the outside review.
- Two Linux computers with systemd: one for Popcorn, one only for the tester. The tester runs code that AI wrote, so keep nothing else on it. Use the newest Debian or Ubuntu on both. Their own `/usr/bin/python3` must be 3.11 or newer, because the services start exactly that one.

Ask which of these are missing, and get them first.

## 1. Popcorn's computer

Make a user named `popcorn` with the home `/home/popcorn`. The review starter expects that exact name and place. Install Git, Chrome, `xauth`, TigerVNC and `bubblewrap`, which shuts in the tests the bot writes. If the plan holds PDFs, install `poppler-utils` too. As root, clone this repo to `/opt/popcorn-factory`, owned by root, so the bot cannot change its own rules.

**Check:** `/usr/bin/python3 --version` shows 3.11 or newer, and `/usr/bin/setpriv --help` lists `--landlock-access`, which the outside review needs. If not, use a newer system. Then, as `popcorn`, clone this repo once more into a temporary folder and run `python3 factory/try_it.py` in it. It ends with every part passed and put together. Delete that folder. The demo cannot run from `/opt`, because Git refuses a folder that another user owns. Then `sudo -u popcorn python3 -c "import sys; sys.path.insert(0, '/opt/popcorn-factory/factory'); import gate; print(gate.network_block_works())"` prints `True`. If it prints `False`, this computer does not let `bubblewrap` work. Stop and tell the person.

## 2. Put the plan in PROJECT

On a branch named `factory/popcorn-line`, made from the main branch:

- Copy `factory/AGENTS.md`, `factory/README.md`, `factory/PLAN.md`, `factory/HOW-TO-USE-POPCORN.md` and `factory/gate.py` from here. In `factory/README.md`, change the repo name to PROJECT.
- If PROJECT has no `AGENTS.md` at its top, copy `AGENTS.md` from the top of this repo there. Dot falls back on it. If PROJECT has one, leave it.
- Add `factory/tasks.json` holding `{"schema": 1, "line_branch": "factory/popcorn-line", "tasks": []}`.
- Put the whole plan in `plan/owner/`. Nothing else goes in that folder. Do not shorten, mend or reword it. Add it with `git add -f plan/owner`, because Git silently leaves out files that a `.gitignore` names.

Push the branch. Never push to main.

**Check:** `python3 /opt/popcorn-factory/factory/planner/plan_map.py sections --plan plan/owner` lists the headings of the person's plan. Compare them with the files yourself: every file in the folder must be in the list. Keep the list for step 3.

## 3. Popcorn's access to PROJECT

As `popcorn`, make the SSH key `/home/popcorn/.ssh/PROJECT_ed25519`, used for PROJECT only, without a passphrase. The person adds its public half to PROJECT on GitHub as a deploy key that may write. Put GitHub's SSH host keys in `/home/popcorn/.ssh/known_hosts`, and compare them with the ones GitHub publishes in its documentation.

Git does not find this key by itself. Before every Git command in this step run `export GIT_SSH_COMMAND="ssh -i /home/popcorn/.ssh/PROJECT_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes"`.

Clone PROJECT twice, on `factory/popcorn-line`: `/home/popcorn/PROJECT-line` and `/home/popcorn/PROJECT-gate`. Clone it a third time, on the same branch, as `/home/popcorn/line`. The bot reads the how-to there, and the runner expects that exact name.

In the first clone set `git config user.name` and `git config user.email`. They are the author of every plan Popcorn publishes, so ask the person which name and address may be seen in PROJECT.

**Check:** `git push --dry-run origin factory/popcorn-line` works in the first clone, and `git config --get user.email` prints the address. `git branch --show-current` prints `factory/popcorn-line` in all three clones. Run the check of step 2 again with `--plan /home/popcorn/PROJECT-line/plan/owner`: it must print exactly the same list, or part of the plan never reached GitHub.

## 4. Popcorn's home

Make `/home/popcorn/popcorn-door-PROJECT`, owned by `popcorn`, mode 0700, with the folders `plans`, `state` and `memory`, and the empty files `MEMORY.md` and `approved.txt`. Below it is called HOME.

- Copy the whole folder `/opt/popcorn-factory/factory` to `HOME/factory`, owned by root and readable by `popcorn`. Copy it, do not link it: the guard compares full paths. After an update of this repo, copy it again.
- Copy `CLAUDE.md` and `SOUL.md` from `factory/bot/template/`. Replace `{{HOME}}` with HOME, `{{PY}}` with the path of Python, `{{DOOR}}` with `HOME/factory/bot/kit/popcorn_door.py`, `{{CLONE}}` with `/home/popcorn/line` and `{{RULES}}` with `/opt/popcorn-factory/AGENTS.md`.
- Write `helper-settings.json` from `factory/helper/settings.example.json`, with the two names exactly as Slack shows them. `lock_dir` must be a path whose parent folder exists.
- Write `popcorn.json`. Every path is a full path. Leave out `video`: filming pages is optional and made for a Mac.

```json
{
  "project": "PROJECT",
  "clone": "/home/popcorn/PROJECT-line",
  "gate_checkout": "/home/popcorn/PROJECT-gate",
  "remote": "origin",
  "line": "factory/popcorn-line",
  "gate": "HOME/factory/gate.py",
  "keeper": "HOME/factory/helper/keeper.py",
  "line_guard": "HOME/factory/helper/line_guard.py",
  "slack": "HOME/factory/helper/slack_window.py",
  "settings": "HOME/helper-settings.json",
  "approved": "HOME/approved.txt",
  "signers": "HOME/server-signers",
  "grokctl": "HOME/factory/bot/kit/grokctl_linux.py",
  "jobctl": "HOME/not-used",
  "python": "/usr/bin/python3",
  "remote_only": true,
  "line_only_assembly": true,
  "budget": {"minutes": 360, "refusals": 15, "reminders": 40}
}
```

- Write `HOME/door.sh`, mode 0755, with the browser socket from step 6. Keep every `export` at the start of its own line, because the runner reads those lines too:

```bash
#!/bin/bash
export GIT_SSH_COMMAND="ssh -i /home/popcorn/.ssh/PROJECT_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes"
export RELEASE=HOME/factory PYTHON=/usr/bin/python3
export PATH=HOME/factory/bin:/usr/local/bin:/usr/bin:/bin:/home/popcorn/.local/bin
export POPCORN_CHROME_SOCKET=SOCKET
cd / && exec python3 -B HOME/factory/bot/kit/popcorn_door.py --home HOME "$@"
```

`signers` comes from step 5. Until then `status` refuses, and that is right.

## 5. The tester

On the second computer, as root, clone this repo and read `factory/tester/README.md` and `install.sh` before running anything. The installer stops if one of these is missing, so make them first:

1. Install Git and the system packages `polkitd`, `nodejs` and `npm`. Without `polkitd` the tester may not start its closed room. The tests must find Node inside a closed room, so copy its parts: `mkdir -p /opt/popcorn/node/bin`, `cp -L "$(command -v node)" /opt/popcorn/node/bin/node`, and `cp -rL /usr/share/nodejs /opt/popcorn/nodejs`. All of it belongs to root, and only root may write to it.
2. Make the account: `useradd --system --user-group --home-dir /var/lib/popcorn --shell /usr/sbin/nologin popcorn`. Then `install -d -o root -g popcorn -m 0750 /etc/popcorn`.
3. Make one SSH key for the tester, without a passphrase: `/etc/popcorn/PROJECT_ed25519`, owned by `popcorn`, mode 0600. The person adds it to PROJECT on GitHub as a second deploy key that may write. The tester also signs its verdicts with it.
4. Write `/etc/popcorn/tester.env` with the line `POPCORN_SIGNING_KEY=/etc/popcorn/PROJECT_ed25519`, owner root, group `popcorn`, mode 0640.
5. Put GitHub's SSH host keys in `/etc/popcorn/known_hosts`, readable by `popcorn`, checked as in step 3.
6. Write the project list. `name` must be the repo's own name in small letters, and the other values must match it:

```json
[
  {
    "name": "PROJECT",
    "checkout": "/var/lib/popcorn/projects/PROJECT",
    "line": "factory/popcorn-line",
    "origin": "git@github.com:OWNER/REPO.git",
    "ssh_key": "/etc/popcorn/PROJECT_ed25519",
    "line_only_assembly": true
  }
]
```

Then run `install.sh --projects FILE` as root.

On Popcorn's computer, write `HOME/server-signers` with one line: `popcorn-gate@localhost namespaces="git" `, then the tester's public key, `ssh-ed25519` and the long word after it.

**Check:** the installer ends with `Installed Popcorn`, and `/var/lib/popcorn/alive.json` on the tester shows a time from the last minute. In the same file, under PROJECT, `last_good_look` must also be from the last minute and `last_error` must be `null`. The time alone only says that the tester runs, not that it can reach GitHub. Then `HOME/door.sh status`, run as `popcorn`, prints `Running job none`.

## 6. Slack

Follow the Linux part of `factory/helper/README.md` to start Popcorn's own screen and browser. The screen has no network port. To let the person see it, run `ssh -L 5902:/run/popcorn-screen/vnc.sock root@COMPUTER` on the person's own computer, leave it open, and only if nobody else is signed in to that computer: while it is open, anyone on it can use this screen. Then open `localhost:5902` in the TigerVNC viewer. They sign in to Slack there and open the chat with Dot. Close the connection afterwards.

**Check:** both services are active, and the person sees their own chat with Dot on that screen.

## 7. Claude and Grok

Install both for the user `popcorn`, in `/home/popcorn/.local/bin`. The person signs in to each.

**Check:** Claude answers a one-word question when run as `popcorn`. Grok must answer through the same closed starter the real reviews use, so run this as `popcorn`. It prints an answer that ends with `VERDICT: PASS`:

```bash
umask 077
mkdir -p ~/setup-check/review-one/checkout && cd ~/setup-check/review-one/checkout
echo 'print("hello")' > hello.py
python3 -B /opt/popcorn-factory/factory/bot/kit/grokctl_linux.py --cwd "$PWD" --artifact-dir "$(dirname "$PWD")/artifacts" review 'Read hello.py. Say what it prints. End with exactly one line: VERDICT: PASS'
```

Then delete `~/setup-check`.

## 8. Start it

Copy `factory/runner/popcorn-runner.service` to `/etc/systemd/system/popcorn-runner-PROJECT.service`. Replace every `sampleapp` with PROJECT and change nothing else. `--home` is then HOME, and `--plan` is the plan in the first clone.

Make `/etc/popcorn-runner`. Show the person what will be built and what it may cost them. Only after their yes, make the empty file `/etc/popcorn-runner/PROJECT-new-jobs-ok`. Popcorn sends nothing to Dot without it. Then enable and start the service.

**Check:** `runner.log` in its state folder says `planning the map`.

## 9. Prove it works

Leave it alone. Do not write plans, answer for Dot, or restart jobs. If you have to, it is not working, and you say so. The one exception is the next part, and only with the person's own answer.

**Check:** all four are true, and you show each one:

1. `python3 /opt/popcorn-factory/factory/planner/plan_map.py check --plan /home/popcorn/PROJECT-line/plan/owner --map HOME/plans/MAP.json --planned /var/lib/popcorn-runner-PROJECT/planned.json`, run as `popcorn`, prints `MAP OK`.
2. The person has read the parts listed under `owner` and `not_software` in that map.
3. The first job has a `PASSED` verdict from the tester and its review says PASS.
4. `runner.log` shows the next job starting by itself, or, if the map holds only one job, `the whole plan is built`.

Popcorn is then set up. The plan is finished only when `runner.log` says `the whole plan is built`.

## When it waits for the person

Some things only the person can decide. When nothing else is left to do, `runner.log` says `the plan waits for the owner` with the questions. Ask the person. Never answer for them. Then, as `popcorn`, write their answer in `HOME/plans/MAP.json`:

- A question inside a job has `"owner": true`. Replace that with `"answer": "THEIR WORDS"` and `"source": "the owner, DATE"`.
- A section under `owner`: take it out of there. If it must be built, put it in a new job at the end of `jobs`: `{"name": "two-to-six-plain-words", "needs": [], "sections": ["THE ID"], "gaps": [{"question": "WHAT WAS ASKED", "answer": "THEIR WORDS", "source": "the owner, DATE"}]}`. If nothing must be built, put it under `not_software` with their reason.

Change nothing else in the file.

**Check:** the first command in step 9 prints `MAP OK` (leave out `--planned` and its file if that file does not exist yet), and `runner.log` goes on by itself within a few minutes.

## To stop it

Make the empty file `/etc/popcorn-runner/OFF`. Remove it to go on.
