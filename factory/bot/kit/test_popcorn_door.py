import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import popcorn_door
from popcorn_door import identity

HERE = Path(__file__).resolve().parent
REF = HERE.parent / "in"
DOOR = HERE / "popcorn_door.py"
JOB = "hello-world"
BUILD = f"factory/builds/{JOB}"
LINE = "factory/popcorn-line"
TASK = "write-greeting"
SIGN_IN_NOTICE = "Slack needs you to sign in again."
FAKE = r'''
import json, subprocess, sys, time
from pathlib import Path
base = Path(__file__).parent
tool = Path(__file__).stem
args = sys.argv[1:]
controls = json.loads((base / 'controls.json').read_text())
message = None
if tool == 'slack' and args[2] == 'deliver':
    message = Path(args[3]).read_text()
row = [tool, args, message, str(Path.cwd())]
with (base / 'calls').open('a') as log:
    log.write(json.dumps(row) + '\n')
if tool == 'slack':
    state = base / 'state/hello-world/job.json'
    if args[2] == 'last-reply':
        if controls.get('observe_answer'):
            (base / 'during-answer').write_text(state.read_text())
        if 'reply_exit' in controls:
            if output := controls.get('reply_error'):
                print(output)
            sys.exit(controls['reply_exit'])
        words = controls.get('reply_words', 'KEEPER ready')
        if '--code' in args:
            words += ' ' + args[args.index('--code') + 1]
        print(json.dumps(controls.get('reply', {'text': words,
                                                'ts': str(time.time())})))
    else:
        if message.startswith('GO '):
            (base / 'during-go').write_text(state.read_text())
        kind = 'go' if message.startswith('GO ') else 'ask'
        code = controls.get(kind, 0)
        if isinstance(code, list):
            attempts = sum(old[0] == 'slack' and old[1][2:4] == args[2:4]
                           for old in map(json.loads, (base / 'calls').read_text().splitlines()))
            code = code[min(attempts - 1, len(code) - 1)]
            if code in (0, 6):
                with (base / 'presses').open('a') as log:
                    log.write(kind + '\n')
        if code == 6:
            print(json.dumps({'unseen_at': time.time()}))
            if notice := controls.get('unseen_notice'):
                print(notice, file=sys.stderr)
        elif code:
            print('raw send failure')
        else:
            print(controls.get('go_receipt', json.dumps({'pressed': True, 'at': time.time()}))
                  if message.startswith('GO ') else json.dumps({'pressed': True, 'at': time.time()}))
        sys.exit(code)
elif tool == 'line_guard' and args[0] == 'approve':
    tip = subprocess.check_output(['git', '-C', str(base / 'remote.git'), 'rev-parse',
                                   'refs/heads/' + controls.get('line', 'factory/popcorn-line')],
                                  text=True).strip()
    assert sys.argv[-1] != tip
    sys.exit(controls.get('approve', 0))
elif tool == 'grokctl':
    assert Path('factory/builds/hello-world/greet.txt').read_text().startswith('hello')
    if controls.get('hold_review'):
        while not (base / 'release-review').exists():
            time.sleep(0.02)
    print(controls.get('review', 'Sound result.\nVERDICT: PASS'))
    sys.exit(controls.get('review_exit', 0))
else:
    name = 'person' if '--wait-for-person' in args else tool
    if name == 'keeper' and controls.get('probe_keeper'):
        sys.dont_write_bytecode = True
        sys.path.insert(0, controls['probe_keeper'])
        import keeper
        keeper.boot_id = lambda: controls['boot_id']
        from types import SimpleNamespace
        state = Path(args[args.index('--state') + 1])
        params = SimpleNamespace(repo=args[args.index('--repo') + 1],
                                 line=args[args.index('--line') + 1],
                                 run_gate=None, send=True, loop=0)
        def send(*_):
            (base / 'keeper-sent').touch()
            raise AssertionError('reminder sent after the cap')
        while True:
            entry = keeper.tick(params, state, send=send)
            if not entry.get('skipped'):
                scratch = base / 'keeper-probe.tmp'
                scratch.write_text(json.dumps(entry))
                scratch.replace(base / 'keeper-probe')
            if (base / 'release-keeper').exists():
                break
            time.sleep(0.05)
        sys.exit(0)
    if name == 'line_guard' and controls.get('check_since'):
        subprocess.run(['git', '-C', args[args.index('--checkout') + 1], 'cat-file', '-e',
                        args[args.index('--since') + 1] + '^{commit}'], check=True)
    delay, code = controls.get(name, [20, 0])
    if delay is None:
        while not (base / ("release-" + name)).exists():
            time.sleep(0.02)
    else:
        time.sleep(delay)
    print(f'{name} detail', flush=True)
    sys.exit(code)
'''
SHARED_CHAT = r'''
import json, sys, time
from datetime import datetime
from pathlib import Path

root = Path(__file__).parent
args = sys.argv[1:]
if args[0] == '--settings':
    args = args[2:]
if args[0] == 'last-reply':
    import slack_impl as window
    sys.modules['slack_window'] = window
    from test_slack_window import Slack
    slack = Slack(json.loads((root / 'window.json').read_text()))
    slack.now = datetime(2026, 1, 1, 13).timestamp()
    window.call = slack.call
    window.time.time = lambda: slack.now
    sys.exit(window.main(['--settings', str(root / 'settings.json'), *args]))

text = Path(args[1]).read_text()
typing = root / 'typing'
try:
    typing.mkdir()
except FileExistsError:
    (root / 'overlap').touch()
    raise
try:
    assert (root / 'dot.lock').is_dir(), 'sender did not take the shared lock'
    if text.startswith('GO ') and not (root / 'go-started').exists():
        (root / 'go-started').touch()
        deadline = time.monotonic() + 10
        while not (root / 'reminder-attempted').exists():
            assert time.monotonic() < deadline, 'keeper did not try to send during GO'
            time.sleep(0.02)
    time.sleep(0.15)
    at = datetime(2026, 1, 1, 12).timestamp() + 2 * len(list(root.glob('sent-*')))
    scratch = root / 'receipt.tmp'
    scratch.write_text(json.dumps([at, text]))
    scratch.rename(root / f'sent-{at}')
    print(json.dumps({'pressed': True, 'at': at}))
finally:
    typing.rmdir()
'''
SHARED_KEEPER = r'''
import sys, time
from pathlib import Path

sys.dont_write_bytecode = True
import keeper_impl as keeper

root = Path(__file__).parent
keeper.QUIET_WAIT = keeper.READY_WAIT = -1
tick = keeper.tick

def send(text, state):
    result = keeper.send_to_dot(text, state)
    (root / 'reminder-attempted').touch()
    deadline = time.monotonic() + 10
    while result['result'] == 'Dot is locked by another job' and time.monotonic() < deadline:
        time.sleep(0.02)
        result = keeper.send_to_dot(text, state)
    return result

def pass_once(args, state):
    if not (root / 'go-started').exists():
        return {}
    return tick(args, state, send=send)

keeper.tick = pass_once
if '--loop' in sys.argv:
    sys.argv[sys.argv.index('--loop') + 1] = '1'
sys.exit(keeper.main())
'''
CLICKS = [{"name": "Open", "target": "#open", "visible": "#panel"}]
FAKE_VIDEO = r'''
import json, subprocess, sys
from pathlib import Path

site, clicks, job = sys.argv[1:]
base = Path(__file__).parent
site, clicks = Path(site), Path(clicks)
assert site.joinpath("index.html").read_text() in ("original page", "repaired page")
assert json.loads(clicks.read_text()) == [{"name": "Open", "target": "#open", "visible": "#panel"}]
commit = subprocess.check_output(["git", "-C", site, "rev-parse", "HEAD"], text=True).strip()
with (base / "video-calls").open("a") as log:
    log.write(json.dumps([str(site), str(clicks), job, commit, site.joinpath("index.html").read_text()]) + "\n")
mode = json.loads((base / "controls.json").read_text()).get("video")
out = base / f"made-{job}.mp4"
if mode == "missing":
    out.unlink(missing_ok=True)
else:
    out.write_bytes(b"fake video")
if mode != "bad json":
    print(json.dumps({"video": str(out)}), flush=True)
print("last video diagnostic", file=sys.stderr)
sys.exit(9 if mode == "fail" else 0)
'''


class LinuxProcessTest(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.proc = Path(temp)
        self.boot_file = self.proc / "sys/kernel/random/boot_id"
        self.boot_file.parent.mkdir(parents=True)
        self.boot_file.write_text("first-boot\n")
        self.enterContext(patch.object(popcorn_door.sys, "platform", "linux"))
        self.enterContext(patch.object(popcorn_door, "PROC", self.proc, create=True))

    def process(self, pid, group=42, state="S", uid=None):
        directory = self.proc / str(pid)
        directory.mkdir()
        fields = [state, "1", str(group), *["0"] * 16, "500", "0"]
        (directory / "stat").write_text(f"{pid} (odd ) [name] (here) {' '.join(fields)}\n")
        uid = os.geteuid() if uid is None else uid
        (directory / "status").write_text(f"Name:\todd\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (directory / "cmdline").write_bytes(b"python\0-o\0with space\0\0")
        return directory

    def test_identity_and_group_use_start_time_command_owner_and_boot(self):
        self.process(42)
        self.process(43, group=77)
        self.process(44, state="Z")
        self.process(45, uid=os.geteuid() + 1)
        self.process(46).joinpath("cmdline").unlink()
        self.process(47).joinpath("stat").write_bytes(b"incomplete stat")
        expected = [[500, "first-boot"], ["python", "-o", "with space", ""]]
        self.assertEqual(identity(42), expected)
        self.assertEqual(popcorn_door.group_identities(42), {42: expected})
        for pid in (44, 45, 46, 47, 48, -1, True):
            with self.subTest(pid=pid):
                self.assertIsNone(identity(pid))
        self.boot_file.write_text("next-boot\n")
        self.assertNotEqual(identity(42), expected)
        self.boot_file.unlink()
        self.assertIsNone(identity(42))

    def test_process_that_exits_after_command_read_is_ignored(self):
        directory = self.process(42)
        self.assertIsNotNone(identity(42))
        read = Path.read_bytes

        def exit_after_command(path):
            result = read(path)
            if path == directory / "cmdline":
                shutil.rmtree(directory)
            return result

        with patch.object(Path, "read_bytes", exit_after_command):
            self.assertIsNone(identity(42))
        self.assertFalse(directory.exists())

    def test_resume_rebases_keeper_state_after_a_linux_reboot(self):
        previous = self.proc / "previous"
        previous.mkdir()
        (previous / "memory.json").write_text(json.dumps(
            {"boot": "previous-boot", "started_at": 200, "listened_at": 290}))
        (previous / "ledger.jsonl").write_text('{"at": 300}\n')
        resumed = self.proc / "resumed"
        with patch.object(popcorn_door.time, "monotonic", return_value=150):
            popcorn_door.carry_keeper_state(previous, resumed)
        self.assertEqual(json.loads((resumed / "memory.json").read_text()),
                         {"boot": "first-boot", "started_at": 50, "listened_at": 140})
        self.assertEqual(json.loads((resumed / "ledger.jsonl").read_text()), {"at": 150})


class DoorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory(prefix="popcorn-suite-")
        cls.addClassCleanup(cls.scratch.cleanup)
        cls.seed = Path(cls.scratch.name) / "seed"
        cls.git(cls.scratch.name, "init", "-q", "-b", LINE, str(cls.seed))
        (cls.seed / "factory").mkdir()
        (cls.seed / "factory/tasks.json").write_text('{"tasks": []}\n')
        cls.git(cls.seed, "add", ".")
        cls.git(cls.seed, "commit", "-qm", "base")

    @staticmethod
    def git(cwd, *args):
        run = subprocess.run(
            ["git", "-C", str(cwd), "-c", "user.name=Fixture", "-c",
             "user.email=fixture@localhost", *args],
            capture_output=True, text=True, check=True,
        )
        return run.stdout.strip()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.scratch.name)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.remote = self.home / "remote.git"
        self.clone = self.home / "clone"
        self.git(self.home, "clone", "-q", "--bare", str(self.seed), str(self.remote))
        self.git(self.home, "clone", "-q", str(self.remote), str(self.clone))
        self.git(self.clone, "config", "user.name", "Fixture")
        self.git(self.clone, "config", "user.email", "fixture@localhost")
        self.plan = self.home / "plans" / JOB
        self.queue = self.plan.parent / "QUEUE.txt"
        (self.plan / "tests").mkdir(parents=True)
        (self.plan / "SPEC.md").write_text("Write the greeting.\n")
        (self.plan / "tests/test_check.py").write_text(
            'from pathlib import Path\nassert Path(__file__).resolve().parents[1].joinpath("greet.txt").read_text() == "hello"\n'
        )
        self.row = dict(id=TASK, needs=[], files=[f"{BUILD}/greet.txt"],
                        spec=f"{BUILD}/SPEC.md", done=f"python3 -B {BUILD}/tests/test_check.py",
                        before_task="\n".join(f"step {i}" for i in range(12)))
        self.rows(self.row)
        for name in ("slack", "keeper", "line_guard", "grokctl"):
            path = self.home / (name + ".py")
            path.write_text("#!" + sys.executable + "\n" + FAKE)
            path.chmod(0o700)
        shutil.copyfile(REF / "add_task_rows.py", self.home / "add_task_rows.py")
        self.controls()
        self.config = dict(clone=str(self.clone), remote=str(self.remote), line=LINE,
                           gate_checkout=str(self.clone), gate=str(REF / "gate.py"),
                           keeper=str(self.home / "keeper.py"), slack=str(self.home / "slack.py"),
                           line_guard=str(self.home / "line_guard.py"), grokctl=str(self.home / "grokctl.py"),
                           settings=str(self.home / "settings.json"), approved=str(self.home / "approved"),
                           jobctl=str(self.home / "jobctl"), python=sys.executable)
        self.config_file = self.home / "popcorn.json"
        self.config_file.write_text(json.dumps(self.config))
        self.dot_lock = self.home / "dot.lock"
        Path(self.config["settings"]).write_text(json.dumps(dict(
            sender_name="Example Sender", dot_name="example-helper", lock_dir=str(self.dot_lock))))
        shutil.copyfile(REF / "popcorn_settings.py", self.home / "popcorn_settings.py")
        self.addCleanup(self.cleanup_processes)

    def cleanup_processes(self):
        if (self.home / "state").exists():
            self.door("stop", job=None)

    def controls(self, **values):
        (self.home / "controls.json").write_text(json.dumps(values))

    def release(self, *names, job=JOB):
        for name in names:
            (self.home / ("release-" + name)).touch()
        directory = self.home / "state" / job
        deadline = time.monotonic() + 5
        while not all(list(directory.glob(f"*-{name}.log.exit")) for name in names):
            if time.monotonic() >= deadline:
                self.fail("timed out waiting for the fixture workers to exit")
            time.sleep(0.03)

    def calls(self):
        log = self.home / "calls"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def assert_deliverable_messages(self, job):
        with patch.object(sys, "path", [str(HERE.parent / "slack"), *sys.path]):
            import slack_window

        directory = self.home / "state" / job
        sent = [(args[3], args[4]) for tool, args, _, _ in self.calls()
                if tool == "slack" and args[2] == "deliver"
                and Path(args[3]).parent == directory]
        self.assertEqual(len(sent), 2)
        for path, marker in sent:
            with self.subTest(message=Path(path).name):
                # Reaching window lookup means the real sender accepted the message.
                find_window = patch.object(slack_window, "find_window",
                                           side_effect=LookupError)
                with find_window as find, self.assertRaises(LookupError):
                    slack_window.deliver(path, marker)
                find.assert_called_once_with()

    def rows(self, *rows):
        (self.plan / "tasks.json").write_text(json.dumps(rows))

    def video_plan(self):
        (self.plan / "video.json").write_text(json.dumps(dict(page="site", clicks=CLICKS)))
        program = self.home / "film"
        program.write_text("#!" + sys.executable + "\n" + FAKE_VIDEO)
        program.chmod(0o700)
        self.config["video"] = str(program)
        self.config_file.write_text(json.dumps(self.config))
        self.row["files"].append(f"{BUILD}/site/")
        self.rows(self.row)

    def publish_page(self):
        self.video_plan()
        self.ready()
        site = self.clone / BUILD / "site"
        site.mkdir()
        (site / "index.html").write_text("original page")
        self.pass_gate()

    def door(self, verb, code=None, job=JOB, script=DOOR):
        argv = [sys.executable, "-I", "-B", str(script), "--home", str(self.home), verb]
        if job is not None:
            argv.extend(["--job", job])
        run = subprocess.run(argv, capture_output=True, text=True, timeout=35)
        output = run.stdout + run.stderr
        if code is not None:
            self.assertEqual(run.returncode, code, output)
        self.assertNotIn("Traceback", output)
        return output.strip()

    def timed_door(self, verb, *options, code=0, job=JOB, on_sleep=None,
                   elapsed=lambda: 0):
        output = StringIO()
        sleeps = []

        def sleep(seconds):
            if verb in ("go", "resume") and (seconds == 2 or 0 < seconds < 0.1):
                time.sleep(seconds)
            else:
                sleeps.append(seconds)
                if on_sleep:
                    on_sleep(len(sleeps))

        clock = time if verb == "stop" else SimpleNamespace(
            monotonic=lambda: elapsed() + sum(sleeps), sleep=sleep, time=time.time)
        argv = [str(DOOR), "--home", str(self.home), verb, *options]
        if job is not None:
            argv.extend(["--job", job])
        with (patch.object(sys, "argv", argv), patch.object(popcorn_door, "time", clock),
              warnings.catch_warnings(),
              redirect_stdout(output), redirect_stderr(output)):
            warnings.simplefilter("ignore", ResourceWarning)
            status = popcorn_door.main()
        self.assertEqual(status, code, output.getvalue())
        return output.getvalue().strip(), sleeps

    def stale_gate(self, *clone_options):
        checkout = self.home / "gate-checkout"
        self.git(self.home, "clone", "-q", *clone_options, str(self.remote), str(checkout))
        self.config["gate_checkout"] = str(checkout)
        self.config_file.write_text(json.dumps(self.config))
        return checkout

    def tip(self):
        return self.git(self.remote, "rev-parse", f"refs/heads/{LINE}")

    def push(self, message, branch=LINE):
        self.git(self.clone, "add", ".")
        self.git(self.clone, "commit", "-qm", message)
        self.git(self.clone, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")

    def ready(self, *, real_line_guard=False):
        if real_line_guard:
            self.config["line_guard"] = str(REF / "line_guard.py")
            self.config_file.write_text(json.dumps(self.config))
        self.door("publish", 0)
        self.door("ask", 0)
        self.door("answer", 0)

    def pass_gate(self, task=TASK, greeting="hello"):
        self.judge_task(task, "greet.txt", greeting)

    def judge_task(self, task, name, contents, verdict="PASSED"):
        (self.clone / BUILD / name).write_text(contents)
        self.push("worker", f"dot/{task}")
        check = subprocess.run([sys.executable, "-I", "-B", str(REF / "gate.py"), "poll",
                                "--repo", str(self.clone), "--line", LINE], text=True, capture_output=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        judged = next(row for row in json.loads(check.stdout)["judged"]
                      if row["task"] == task)
        self.assertEqual(judged["verdict"], verdict, judged)
        if verdict == "PASSED":
            self.assertEqual(judged["faults"], [])
        self.git(self.clone, "reset", "--hard", f"origin/{LINE}")
        return judged["faults"]

    def finish_review(self, job=JOB, release=False):
        if release:
            (self.home / "release-review").touch()
        deadline = time.monotonic() + 5
        while not list((self.home / "state" / job).glob("review-*/review.log.exit")):
            if time.monotonic() >= deadline:
                self.fail("timed out waiting for the fixture reviewer to exit")
            time.sleep(0.02)

    def repair_plan(self, job, task, greeting, needs):
        build = f"factory/builds/{job}"
        plan = self.home / "plans" / job
        (plan / "tests").mkdir(parents=True)
        (plan / "SPEC.md").write_text(f"Repair the greeting to {greeting}.\n")
        (plan / "tests/test_check.py").write_text(
            f"from pathlib import Path\nassert Path('{BUILD}/greet.txt').read_text() == {greeting!r}\n")
        row = self.row | dict(id=task, needs=needs, spec=f"{build}/SPEC.md",
                              done=f"python3 -B {build}/tests/test_check.py")
        (plan / "tasks.json").write_text(json.dumps([row]))
        return plan / "tasks.json", row

    def old_start(self):
        directory = self.home / "state" / JOB
        state = directory / "job.json"
        data = json.loads(state.read_text())
        programs = {}
        for worker, code in (("keeper", 7), ("line_guard", 3)):
            log = directory / f"old-{worker}.log"
            log.write_text("earlier start\n")
            log.with_suffix(".log.exit").write_text(str(code))
            programs[worker] = dict(pid=0, identity=[], log=str(log))
        data.setdefault("runs", []).insert(0, dict(programs=programs, go=False))
        state.write_text(json.dumps(data))

    def blocked_plan(self):
        (self.plan / "tests/test_check.py").write_text(
            f"from pathlib import Path\n"
            f"assert Path('{BUILD}/greet.txt').read_text().startswith('hello')\n"
        )
        (self.plan / "tests/test_together.py").write_text(
            f"from pathlib import Path\nroot = Path('{BUILD}')\n"
            "assert (root / 'greet.txt').read_text().startswith('hello!')\n"
            "assert (root / 'title.txt').read_text() == 'title'\n"
            "assert (root / 'footer.txt').read_text() == 'footer'\n"
            "assert (root / 'ready.txt').read_text() == 'ready'\n"
        )
        for name in ("title", "footer"):
            (self.plan / f"tests/test_{name}.py").write_text(
                f"from pathlib import Path\nassert Path('{BUILD}/{name}.txt').is_file()\n")
        title = self.row | dict(id="write-title", files=[f"{BUILD}/title.txt"],
                                done=f"python3 -B {BUILD}/tests/test_title.py")
        footer = self.row | dict(id="write-footer", files=[f"{BUILD}/footer.txt"],
                                 done=f"python3 -B {BUILD}/tests/test_footer.py")
        together = self.row | dict(id="check-together", files=[f"{BUILD}/ready.txt"],
                                   needs=[TASK, title["id"], footer["id"]],
                                   done=f"python3 -B {BUILD}/tests/test_together.py")
        self.rows(self.row, title, footer, together)
        self.ready()

    def land_blocked_parts(self):
        self.pass_gate()
        self.judge_task("write-title", "title.txt", "title")
        self.judge_task("write-footer", "footer.txt", "footer")
        faults = self.judge_task("check-together", "ready.txt", "ready", "REFUSED")
        self.assertIn("AssertionError", " ".join(faults))

    def test_blocked_repair_real_gate_from_publish_to_done(self):
        repair = JOB + "-fix"
        self.blocked_plan()
        self.door("go", 0)
        self.land_blocked_parts()
        self.door("stop", 0)
        self.repair_plan(repair, "repair-greeting", "hello!", [TASK])
        self.door("publish", 0, job=repair)
        state = self.home / "state" / repair / "job.json"
        data = json.loads(state.read_text())
        self.assertEqual(data["published"]["repair"],
                         dict(base=JOB, kind="blocked", unfinished=["check-together"]))
        self.controls(keeper=[None, 7], person=[None, 0], line_guard=[None, 0])
        self.door("ask", 0, job=repair)
        self.door("answer", 0, job=repair)
        self.door("go", 0, job=repair)
        self.assert_deliverable_messages(repair)
        message = (self.home / "state" / repair / "go.txt").read_text().splitlines()
        self.assertEqual(len(message), 1)
        self.assertLessEqual(len(message[0]), 850)
        self.assertIn(f"After the parts of this job pass, finish {JOB} parts "
                      "check-together too.", message[0])
        self.pass_gate("repair-greeting", "hello!")

        output = self.door("result", 0, job=repair).splitlines()
        self.assertIn("repair-greeting PASSED", output)
        self.assertIn("check-together REFUSED", output)
        self.assertIn("ASSEMBLY PASSED current", output)
        self.assertNotIn("DONE", output)
        self.assertIn("before review", self.door("review", 2, job=repair))
        self.assertEqual(self.timed_door("wait", "--minutes", "1", job=repair),
                         ("Still waiting", [60]))
        self.release("keeper", job=repair)
        self.assertIn("DIED keeper exit 7", self.door("result", 0, job=repair))
        notice, _ = self.timed_door("wait", "--minutes", "1", job=repair)
        self.assertIn("DIED keeper exit 7", notice)

        later = JOB + "-fix-two"
        self.repair_plan(later, "repair-again", "hello!!", [TASK, "repair-greeting"])
        refusal = self.door("publish", 2, job=later).splitlines()
        self.assertEqual(len(refusal), 1)
        self.assertIn(f"unfinished repair {repair}", refusal[0])
        data = json.loads(state.read_text())
        data["pending"] = data.pop("published")
        state.write_text(json.dumps(data))
        self.assertEqual(self.door("publish", 2, job=later).splitlines(), refusal)
        self.assertIn("already there", self.door("publish", 0, job=repair))

        self.git(self.clone, "merge", "--no-ff", "--no-commit",
                 "origin/dot/check-together")
        self.judge_task("check-together", "ready.txt", "ready")
        notice, _ = self.timed_door("wait", "--minutes", "1", job=repair)
        self.assertEqual(notice, "NEEDS REVIEW: run result")
        self.door("review", 0, job=repair)
        self.finish_review(repair)
        call = [c for c in self.calls() if c[0] == "grokctl"][-1]
        prompt = call[1][-1]
        for build in (BUILD, f"factory/builds/{repair}"):
            self.assertIn(build + "/SPEC.md", prompt)
            self.assertTrue((Path(call[-1]) / build / "SPEC.md").is_file())
        self.assertIn("no earlier review", prompt)
        self.assertIn(f"{JOB} was blocked", prompt)
        output = self.door("result", 0, job=repair).splitlines()
        parts = (TASK, "write-title", "write-footer", "check-together", "repair-greeting")
        for task in parts:
            self.assertIn(f"{task} PASSED", output)
        self.assertEqual(output[-1], "DONE")
        self.assertNotIn("DIED", "\n".join(output))
        self.assertIn(f"REPAIRED by {repair}", self.door("result", 0).splitlines())

        for name in ("tests/test_together.py", "unowned.txt", "../../tasks.json"):
            with self.subTest(tampered=name):
                path = self.clone / BUILD / name
                if name == "../../tasks.json":
                    rows = json.loads(path.read_text())
                    rows["tasks"][0]["done"] = "true"
                    path.write_text(json.dumps(rows))
                else:
                    path.write_text("changed after review\n")
                self.push("tamper with the base")
                result = self.door("result", 0, job=repair).splitlines()
                self.assertNotIn("DONE", result)
                self.assertIn("before review", self.door("review", 2, job=repair))
                self.assertNotIn("REPAIRED by", self.door("result", 0))
                self.git(self.clone, "revert", "--no-edit", "HEAD")
                self.git(self.clone, "push", "-q", "origin", LINE)

    def test_blocked_repair_refuses_each_missing_precondition(self):
        repair = JOB + "-fix"
        self.blocked_plan()
        self.repair_plan(repair, "repair-greeting", "hello!", [TASK])

        def refuse(reason):
            lines = self.door("publish", 2, job=repair).splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIn(reason, lines[0])

        refuse("no confirmed GO is recorded")
        self.controls(keeper=[None, 0])
        self.door("go", 0)
        refuse("last run is not stopped")
        state = self.home / "state" / JOB / "job.json"
        data = json.loads(state.read_text())
        data["runs"][-1]["stopped"] = True
        state.write_text(json.dumps(data))
        refuse("programs are still alive")
        self.door("stop", 0)
        refuse("no task has PASSED")

    def corrected_plan(self, last="check-together-again"):
        """The test of the last part was wrong: it asked for a greeting no earlier part may write."""
        path = self.plan / "tests/test_together.py"
        path.write_text(path.read_text().replace("hello!", "hello"))
        rows = json.loads((self.plan / "tasks.json").read_text())
        rows[-1]["id"] = last
        self.rows(*rows)
        return rows

    def line_ids(self):
        return [row["id"] for row in json.loads(self.git(self.remote, "show", f"{LINE}:factory/tasks.json"))["tasks"]]

    def test_corrected_plan_replaces_the_unfinished_part_and_keeps_the_passed(self):
        self.blocked_plan()
        self.door("go", 0)
        self.land_blocked_parts()
        self.door("stop", 0)
        self.corrected_plan()
        self.door("publish", 0)
        self.assertEqual(self.line_ids(), [TASK, "write-title", "write-footer", "check-together-again"])
        self.assertNotIn("hello!", self.git(self.remote, "show", f"{LINE}:{BUILD}/tests/test_together.py"))
        self.assertEqual(self.git(self.remote, "show", f"{LINE}:{BUILD}/greet.txt"), "hello")
        self.assertIn("already there", self.door("publish", 0))
        self.assertIn("answer must record a reply", self.door("go", 2))
        self.door("ask", 0)
        self.door("answer", 0)
        self.door("go", 0)
        self.git(self.clone, "pull", "-q", "origin", LINE)
        self.judge_task("check-together-again", "ready.txt", "ready")
        self.timed_door("wait", "--minutes", "1")
        self.door("review", 0)
        self.finish_review()
        output = self.door("result", 0).splitlines()
        self.assertEqual(output[-1], "DONE")
        self.assertNotIn("check-together REFUSED", output)

    def person_note(self, run, text):
        """The person watcher of one run ended with a call for a person."""
        state = self.home / "state" / JOB / "job.json"
        data = json.loads(state.read_text())
        log = self.home / "state" / JOB / f"note-{run}.log"
        log.write_text(text + "\n")
        log.with_suffix(".log.exit").write_text("3")
        data["runs"][run]["programs"]["person"] = dict(pid=0, identity=[], log=str(log))
        state.write_text(json.dumps(data))

    def test_a_call_for_a_person_ends_with_its_plan_or_when_every_part_passed(self):
        self.blocked_plan()
        self.door("go", 0)
        self.land_blocked_parts()
        self.door("stop", 0)
        self.person_note(0, "needs a person: check-together")
        self.assertIn("PERSON person exit 3 needs a person: check-together", self.door("result", 0))
        self.corrected_plan()
        self.door("publish", 0)
        self.assertNotIn("PERSON", self.door("result", 0))
        self.door("ask", 0)
        self.door("answer", 0)
        self.door("go", 0)
        self.door("stop", 0)
        self.person_note(1, "needs a person: check-together-again")
        self.assertIn("PERSON person exit 3 needs a person: check-together-again", self.door("result", 0))
        self.git(self.clone, "pull", "-q", "origin", LINE)
        self.judge_task("check-together-again", "ready.txt", "ready")
        self.assertNotIn("PERSON", self.door("result", 0))

    def test_corrected_plan_when_no_part_has_passed(self):
        self.blocked_plan()
        self.door("go", 0)
        self.door("stop", 0)
        rows = json.loads((self.plan / "tasks.json").read_text())
        self.rows(rows[0] | dict(id="whole-greeting"))
        for name in ("title", "footer", "together"):
            (self.plan / f"tests/test_{name}.py").unlink()
        self.door("publish", 0)
        self.assertEqual(self.line_ids(), ["whole-greeting"])
        listed = self.git(self.remote, "ls-tree", "-r", "--name-only", LINE, "--", BUILD)
        self.assertNotIn("test_together", listed)
        state = json.loads((self.home / "state" / JOB / "job.json").read_text())
        self.assertEqual(state["published"]["ids"], ["whole-greeting"])
        self.assertEqual(state["published"]["after_runs"], 1)
        self.assertNotIn("ask", state)

    def test_corrected_plan_that_landed_before_a_crash_is_picked_up(self):
        self.blocked_plan()
        self.door("go", 0)
        self.land_blocked_parts()
        self.door("stop", 0)
        path = self.home / "state" / JOB / "job.json"
        before = json.loads(path.read_text())
        self.corrected_plan()
        self.door("publish", 0)
        after = json.loads(path.read_text())
        path.write_text(json.dumps(before | {"pending": after["published"]}))
        self.assertIn("already there", self.door("publish", 0))
        self.assertEqual(json.loads(path.read_text()), after)

    def test_corrected_plan_refuses_what_would_hide_or_lose_work(self):
        self.blocked_plan()
        self.controls(keeper=[None, 0])
        self.door("go", 0)
        self.land_blocked_parts()
        rows = self.corrected_plan()
        self.assertIn("already exists on the line", self.door("publish", 2))
        self.door("stop", 0)
        tip = self.tip()
        stays = f"{TASK} has PASSED and must stay as it is"
        for reason, changed in (
            ("id used before", [*rows[:-1], rows[-1] | {"id": "check-together"}]),
            (stays, [rows[0] | {"done": rows[1]["done"]}, *rows[1:]]),
            (stays, rows[1:]),
        ):
            with self.subTest(reason=reason):
                self.rows(*changed)
                self.assertIn(reason, self.door("publish", 2))
        self.rows(*rows)
        (self.plan / "tests/test_check.py").write_text("raise SystemExit(1)\n")
        self.assertIn(f"{TASK} has PASSED and fails the corrected tests", self.door("publish", 2))
        (self.plan / "greet.txt").write_text("mine")
        self.assertIn("greet.txt", self.door("publish", 2))
        self.assertEqual(self.tip(), tip)

    def test_blocked_repair_scope_and_ordinary_follow_up(self):
        repair = JOB + "-fix"
        self.blocked_plan()
        self.door("go", 0)
        self.pass_gate()
        self.door("stop", 0)
        rows, row = self.repair_plan(repair, "repair-greeting", "hello!", [TASK])
        (rows.parent / "tests/test_check.py").write_text(
            f"from pathlib import Path\n"
            f"assert Path('{BUILD}/greet.txt').read_text().startswith('hello!')\n"
        )
        out_of_scope = "outside passed base task files"
        checks = [
            ({"needs": []}, f"repair needs {TASK}"),
            ({"needs": [TASK, "check-together"]}, "unfinished base task check-together"),
            ({"files": [f"{BUILD}/ready.txt"]}, out_of_scope),
            ({"files": [f"{BUILD}/new.txt"]}, out_of_scope),
            ({"files": [f"factory/builds/{repair}/new.txt"]}, out_of_scope),
        ]
        protected = ("tests/", "tests/test_check.py", "SPEC.md", "HOW-IT-WORKS.md", "tasks.json")
        checks.extend(({"files": [f"{BUILD}/{name}"]}, "files entry") for name in protected)
        for changes, reason in checks:
            with self.subTest(changes=changes):
                rows.write_text(json.dumps([row | changes]))
                output = self.door("publish", 2, job=repair).splitlines()
                self.assertEqual(len(output), 1)
                self.assertIn(reason, output[0])
        rows.write_text(json.dumps([row]))
        self.door("publish", 0, job=repair)
        self.pass_gate("repair-greeting", "hello!")
        self.judge_task("write-title", "title.txt", "title")
        self.judge_task("write-footer", "footer.txt", "footer")
        self.judge_task("check-together", "ready.txt", "ready")
        self.controls(review="The repair needs follow-up.\nVERDICT: FIX FIRST")
        self.door("review", 0, job=repair)
        self.finish_review(repair)
        later = JOB + "-fix-two"
        self.repair_plan(later, "repair-again", "hello!!", [TASK, "repair-greeting"])
        self.door("publish", 0, job=later)
        self.pass_gate("repair-again", "hello!!")
        self.controls()
        self.door("review", 0, job=later)
        self.finish_review(later)
        call = [c for c in self.calls() if c[0] == "grokctl"][-1]
        self.assertIn("The repair needs follow-up.", call[1][-1])
        self.queue.write_text(f"{JOB}\nnext-job\n{repair}\n{later}\nother-job\n")
        self.assertEqual(self.door("result", 0, job=later).splitlines()[-2:],
                         ["NEXT next-job", "DONE"])
        result = self.door("result", 0).splitlines()
        self.assertEqual(result[-1], f"REPAIRED by {later}")
        self.assertFalse(any(line.startswith("NEXT ") for line in result))

    def test_repair_real_gate_checks_scope_and_reviews_both_builds(self):
        repair = JOB + "-fix"
        rows, row = self.repair_plan(repair, "repair-greeting", "hello!", [TASK])
        self.assertEqual(len(self.door("check", 2, job=repair).splitlines()), 1)
        (self.plan / "tests/test_check.py").write_text(
            f"from pathlib import Path\nassert Path('{BUILD}/greet.txt').read_text().startswith('hello')\n")
        self.rows(self.row | {"files": [*self.row["files"], f"{BUILD}/source/"]})
        self.door("publish", 0)
        self.assertIn("no confirmed GO is recorded", self.door("check", 2, job=repair))
        self.pass_gate()
        self.assertIn("FIX FIRST", self.door("check", 2, job=repair))
        earlier = "The greeting needs punctuation.\nVERDICT: FIX FIRST"
        self.controls(review=earlier)
        self.door("review", 0)
        self.finish_review()
        for name in ("tests/", "tests/test_check.py", "SPEC.md", "HOW-IT-WORKS.md", "tasks.json"):
            with self.subTest(name=name):
                rows.write_text(json.dumps([row | {"files": [f"{BUILD}/{name}"]}]))
                self.assertIn("files entry", self.door("check", 2, job=repair))
        rows.write_text(json.dumps([row | {"needs": []}]))
        self.assertIn(TASK, self.door("check", 2, job=repair))
        rows.write_text(json.dumps([row | {"needs": [], "files": [f"{BUILD}/source/"]}]))
        self.assertIn(TASK, self.door("check", 2, job=repair))
        rows.write_text(json.dumps([row]))
        self.assertTrue(self.door("check", 0, job=repair).endswith("PLAN OK"))
        self.door("publish", 0, job=repair)
        self.door("ask", 0, job=repair)
        self.door("answer", 0, job=repair)
        self.door("go", 0, job=repair)
        self.assert_deliverable_messages(repair)
        self.door("stop", 0, job=repair)
        self.pass_gate(row["id"], "hello!")
        self.controls(review="Checked the fix and base.\nVERDICT: PASS")
        self.door("review", 0, job=repair)
        self.finish_review(repair)
        call = [c for c in self.calls() if c[0] == "grokctl"][-1]
        for build in (BUILD, f"factory/builds/{repair}"):
            self.assertIn(build + "/SPEC.md", call[1][-1])
            self.assertTrue((Path(call[-1]) / build / "SPEC.md").is_file())
        self.assertIn(earlier, call[1][-1])
        self.assertIn("each earlier fault", call[1][-1])
        self.assertIn("broke", call[1][-1])
        self.assertEqual((Path(call[-1]) / BUILD / "greet.txt").read_text(), "hello!")
        self.assertIn(f"REPAIRED by {repair}", self.door("result", 0).splitlines())
        out = self.door("result", 0, job=repair).splitlines()
        self.assertIn("ASSEMBLY PASSED current", out)
        self.assertIn("DONE", out)
        self.assertIn(f"{JOB} is repaired by {repair}", out)
        out = self.door("result", 0).splitlines()
        self.assertIn(f"REPAIRED by {repair}", out)
        self.assertNotIn("DONE", out)

        later = JOB + "-fix-two"
        rows, row = self.repair_plan(later, "repair-again", "hello!!", [TASK])
        self.assertIn("repair-greeting", self.door("check", 2, job=later))
        rows.write_text(json.dumps([row | {"needs": [TASK, "repair-greeting"]}]))
        self.assertTrue(self.door("check", 0, job=later).endswith("PLAN OK"))

        assembly = self.clone / "factory/verdicts/_assembly.json"
        record = json.loads(assembly.read_text())
        assembly.write_text(json.dumps(record | {"inputs": {}}))
        self.push("Make the previously reviewed assembly stale")
        output = self.door("result", 0).splitlines()
        self.assertIn("ASSEMBLY PASSED stale", output)
        self.assertNotIn(f"REPAIRED by {repair}", output)

    def test_result_ignores_old_death_but_keeps_old_alarm(self):
        self.ready()
        self.old_start()
        self.assertIn("DIED keeper", self.door("result", 0))
        self.controls(keeper=[None, 7])
        self.door("go", 0)
        self.assertNotIn("last result DIED", self.door("status", 0))
        output = self.door("result", 0)
        self.assertNotIn("DIED", output)
        self.assertIn("ALARM line_guard exit 3 earlier start", output)
        self.release("keeper")
        output = self.door("result", 0)
        self.assertIn("DIED keeper exit 7 keeper detail", output)
        self.assertNotIn("DIED keeper exit 7 earlier start", output)
        self.pass_gate()
        self.door("review", 0)
        self.finish_review()
        output = self.door("result", 0)
        self.assertIn("REVIEW PASS", output)
        self.assertIn("ALARM line_guard exit 3 earlier start", output)
        self.assertNotIn("DONE", output.splitlines())

    def test_wait_keeps_polling_until_review_verdict(self):
        self.ready()
        self.door("go", 0)
        self.pass_gate()
        self.controls(hold_review=True, review="A fault.\nVERDICT: FIX FIRST")
        self.door("review", 0)
        state = self.home / "state" / JOB / "job.json"
        before = state.read_bytes()
        output, sleeps = self.timed_door("wait", on_sleep=lambda _: self.finish_review(release=True))
        self.assertEqual(output, "REVIEW FIX FIRST: run result")
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(state.read_bytes(), before)

    def test_wait_for_dead_reviewer_and_ignores_old_death(self):
        self.ready()
        self.old_start()
        # Keep the old death in this fixture and exercise old alarms separately.
        (self.home / "state" / JOB / "old-line_guard.log.exit").write_text("0")
        self.door("go", 0)
        self.assertEqual(self.timed_door("wait", "--minutes", "1")[0], "Still waiting")
        self.pass_gate()
        self.door("stop", 0)
        self.controls(hold_review=True, review_exit=4)
        self.door("review", 0)
        output, sleeps = self.timed_door("wait", on_sleep=lambda _: self.finish_review(release=True))
        self.assertRegex(output, r"^DIED reviewer exit 4.*: run result$")
        self.assertEqual(len(sleeps), 1)

    def test_config_keys_and_job(self):
        self.assertIn("job", self.door("check", 2, job="One"))
        self.assertIn("job", self.door("check", 2, job="one-two-three-four-five-six-seven"))
        self.assertIn("job", self.door("check", 2, job=None))
        for update in ({"extra": "x"}, {"gate": None}, {"clone": "relative"}, {"line": "master"}):
            self.config_file.write_text(json.dumps(self.config | update))
            self.door("check", 2)
        cfg = self.config.copy()
        del cfg["jobctl"]
        self.config_file.write_text(json.dumps(cfg))
        self.door("check", 2)

    def test_optional_project_name(self):
        for name in ("Maple Studio/v2.3-test_run", "A" * 60):
            self.config_file.write_text(json.dumps(self.config | {"project": name}))
            self.door("check", 0)
        for name in ("", "-Maple", "Maple\nStudio", "Maple: Studio", "A" * 61, None, 42):
            with self.subTest(name=name):
                self.config_file.write_text(json.dumps(self.config | {"project": name}))
                self.assertIn("project", self.door("check", 2))

    def test_check_refuses_slack_punctuation_in_project_and_branch(self):
        for project, line, punctuation in (("Maple--Studio", LINE, "hyphens"),
                                          ("Maple...Studio", LINE, "dots"),
                                          ("Maple Studio", "factory/maple--next", "hyphens"),
                                          ("Maple Studio", "factory/maple's", "apostrophe"),
                                          ("Maple Studio", 'factory/maple"s', "double quote")):
            with self.subTest(project=project, line=line):
                self.config_file.write_text(json.dumps(self.config | {"project": project, "line": line}))
                self.assertIn(punctuation, self.door("check", 2))

    def test_two_homes_share_chat_and_stop_independently(self):
        other = DoorTest()
        self.addCleanup(other.doCleanups)
        other.setUp()
        chat = self.home / "chat"
        chat.mkdir()
        for name in ("popcorn_settings.py", "add_task_rows.py"):
            shutil.copyfile(REF / name, chat / name)
        shutil.copyfile(REF / "keeper.py", chat / "keeper_impl.py")
        shutil.copyfile(REF / "slack_window.py", chat / "slack_impl.py")
        shutil.copyfile(HERE.parents[1] / "helper" / "test_slack_window.py", chat / "test_slack_window.py")
        (chat / "keeper.py").write_text(SHARED_KEEPER)
        (chat / "slack_window.py").write_text(SHARED_CHAT)
        settings = chat / "settings.json"
        settings.write_text(json.dumps(dict(sender_name="Example Sender", dot_name="example-helper",
                                            lock_dir=str(chat / "dot.lock"))))
        labels = []
        homes = (self, other)
        for home, name, line in zip(homes, ("Maple Studio", "Maple Studio Extra"),
                                    ("factory/maple", "factory/extra")):
            home.git(home.remote, "branch", line, LINE)
            home.git(home.clone, "checkout", "-qb", line, f"origin/{LINE}")
            home.controls(line=line, line_guard=[None, 0])
            home.config.update(project=name, line=line, settings=str(settings),
                               slack=str(chat / "slack_window.py"), keeper=str(chat / "keeper.py"))
            home.config_file.write_text(json.dumps(home.config))
            home.door("publish", 0)
            labels.append(f"Project {name}, branch {line}")

        for home in (self, *homes):
            home.door("ask", 0)
        older, *asks = [json.loads(path.read_text()) for path in sorted(chat.glob("sent-*"))]

        def code(text):
            matches = re.findall(r"Put the code ([A-Z0-9]{6}) in your answer\.", text)
            self.assertEqual(len(matches), 1, text)
            return matches[0]

        codes = [code(text) for _, text in asks]
        older_code = code(older[1])
        self.assertEqual(len({older_code, *codes}), 3)

        def message(author, at, text, thread=()):
            stamp = datetime.fromtimestamp(at).strftime("Today at %I:%M:%S %p").replace("at 0", "at ")
            return dict(author=author, stamp=stamp, text=text.strip(), replies=len(thread), thread=list(thread))

        window = chat / "window.json"
        main = [message("Example Sender", *ask) for ask in (older, *asks)]
        at = asks[-1][0] + 2
        older_reply = message("example-helper", at, f"KEEPER ready {older_code}.")
        window.write_text(json.dumps([*main, older_reply]))
        missing = "Saw a KEEPER reply without the code for the latest ask."
        self.assertEqual(self.door("answer", 0), missing)
        self.assertEqual(self.timed_door("wait", "--minutes", "1")[0], missing)
        for home in homes:
            job = home.home / "state" / JOB / "job.json"
            old = json.loads(job.read_text())
            old["ask"]["seen"] = True  # A prior version could record a reply without a code.
            job.write_text(json.dumps(old))
            self.assertIn("answer must record", home.door("go", 2))
        for (_, text), label in zip(asks, labels):
            self.assertIn(label, text)
            self.assertIn(f"read back job {JOB}", text)

        for threaded in (False, True):
            for reverse in (False, True):
                with self.subTest(threaded=threaded, reverse=reverse):
                    replies = [message("example-helper", at + 2 + (1 - i if reverse else i),
                                       f"KEEPER answer {i} [{reply_code.lower()}].")
                               for i, reply_code in enumerate(codes)]
                    if threaded:
                        messages = [message("Example Sender", *ask, [reply]) for ask, reply in zip(asks, replies)]
                    else:
                        messages = [*main, *(reversed(replies) if reverse else replies)]
                    window.write_text(json.dumps(messages))
                    for i, home in enumerate(homes):
                        answer = home.door("answer", 0)
                        self.assertIn(replies[i]["text"], answer)
                        self.assertNotIn(replies[1 - i]["text"], answer)

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda home: home.door("go", 0), homes))

        deadline = time.monotonic() + 10
        while len(sent := list(chat.glob("sent-*"))) < 7:
            self.assertLess(time.monotonic(), deadline, "one or more sends are missing")
            time.sleep(0.02)
        messages = [json.loads(path.read_text())[1] for path in sent if
                    path.name != f"sent-{older[0]}"]
        reminder_codes = []
        for label in labels:
            own = [message for message in messages if label + "." in message]
            self.assertEqual(len(own), 3, messages)
            for kind in ("read back job", "GO for", "these tasks are ready"):
                self.assertEqual(sum(kind in message for message in own), 1, own)
            reminder = next(text for text in own if "these tasks are ready" in text)
            self.assertIn(f"Job {JOB}.", reminder)
            reminder_codes.append(code(reminder))
        self.assertEqual(len({older_code, *codes, *reminder_codes}), 5)
        self.assertFalse((chat / "overlap").exists())
        self.door("stop", 0, job=None)
        self.assertNotIn(" alive", self.door("status", 0, job=None))
        self.assertEqual(other.door("status", 0, job=None).count(" alive"), 3)

    def test_valid_plan_passes_check(self):
        self.assertTrue(self.door("check", 0).endswith("PLAN OK"))

    def test_temporary_publish_git_never_launches_automatic_maintenance(self):
        trace = self.home / "git.trace"
        with patch.dict(os.environ, {"GIT_TRACE2_EVENT": str(trace)}):
            self.door("publish", 0)
        events = [json.loads(line) for line in trace.read_text().splitlines()]
        commands = {event["sid"]: event["argv"] for event in events
                    if event["event"] == "start" and any("popcorn-copy-" in arg for arg in event["argv"])}
        self.assertTrue(any("commit" in args for args in commands.values()), commands)
        self.assertTrue(any("fetch" in args for args in commands.values()), commands)
        starts = [(next(word for word in ("fetch", "commit", "merge") if word in commands[event["sid"]]),
                   event["argv"]) for event in events
                  if event["event"] == "child_start" and event["sid"] in commands and
                  "--auto" in event["argv"]]
        self.assertEqual(starts, [])

    def test_video_plan_shape_config_and_ownership(self):
        self.video_plan()
        path = self.plan / "video.json"
        good = path.read_text()
        self.assertTrue(self.door("check", 0).endswith("PLAN OK"))
        for value in ([], {"page": "site"}, dict(page="site", clicks=CLICKS, extra=True),
                      *(dict(page=page, clicks=CLICKS) for page in
                        ("", ".", "/site", "../site", "site/../page", "site//page", "site/./page",
                         "SPEC.md", "SPEC.md/site",
                         "site\\page", "site\npage", 3)),
                      *(dict(page="site", clicks=clicks) for clicks in
                        ([], {}, ["open"], [{"name": "Open", "target": "#open"}],
                         [CLICKS[0] | {"extra": "x"}], [CLICKS[0] | {"visible": 3}]))):
            with self.subTest(value=value):
                path.write_text(json.dumps(value))
                self.assertRegex(self.door("check", 2).splitlines()[-1], r"^video\.json: [^\n]+$")
        for raw in ('{', good.replace('"page":', '"page": "other", "page":'),
                    good.replace('"name":', '"name": "Other", "name":')):
            path.write_text(raw)
            self.assertRegex(self.door("check", 2).splitlines()[-1], r"^video\.json: [^\n]+$")
        path.write_bytes(good.encode("utf-16"))
        self.assertRegex(self.door("check", 2).splitlines()[-1], r"^video\.json: [^\n]+$")
        path.write_text(good)
        self.config_file.write_text(json.dumps(self.config | {"video": "relative"}))
        self.assertEqual(self.door("check", 2), "popcorn.json video must be absolute")
        config = {key: value for key, value in self.config.items() if key != "video"}
        self.config_file.write_text(json.dumps(config))
        self.assertIn("video.json:", self.door("check", 2))
        self.config_file.write_text(json.dumps(self.config))
        for owned in ("video.json", "VIDEO.JSON", "video.json/"):
            self.rows(self.row | {"files": [f"{BUILD}/{owned}"]})
            self.assertIn("files entry is outside the build or names plan tests/spec", self.door("check", 2))

    def test_installed_layout(self):
        kit = self.home / "kit"
        tools = self.home / "tools"
        kit.mkdir()
        tools.mkdir()
        for name in ("popcorn_door.py", "popcorn_guard.py", "kit.json"):
            shutil.copyfile(HERE / name, kit / name)
        shutil.copytree(HERE / "limits", kit / "limits")
        for name in ("bot_guard.py", "slack_window.py", "popcorn_settings.py",
                     "add_task_rows.py"):
            shutil.copyfile(REF / name, tools / name)
        for name in ("keeper", "line_guard"):
            shutil.copyfile(self.config[name], tools / f"{name}.py")
            self.config[name] = str(tools / f"{name}.py")
        shutil.copyfile(self.home / "controls.json", tools / "controls.json")
        (tools / "remote.git").symlink_to(self.remote, target_is_directory=True)
        gate = self.home / "gate" / "gate.py"
        gate.parent.mkdir()
        shutil.copyfile(REF / "gate.py", gate)
        self.config["gate"] = str(gate)
        self.config_file.write_text(json.dumps(self.config))
        script = kit / "popcorn_door.py"
        self.assertTrue(self.door("check", 0, script=script).endswith("PLAN OK"))
        python = sys.executable
        command = shlex.join([python, str(script), "--home", str(self.home), "status"])
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        hook = subprocess.run([python, "-I", "-B", str(kit / "popcorn_guard.py"),
                               "pre", "--home", str(self.home)], input=payload,
                              capture_output=True, text=True, timeout=15)
        with self.subTest("guard"):
            self.assertEqual(hook.returncode, 0, hook.stderr)
        with self.subTest("add_task_rows beside keeper"):
            self.assertIn("PUBLISHED", self.door("publish", 0, script=script))

    def test_direct_entry_point(self):
        run = subprocess.run([sys.executable, "-B", str(HERE / "test_popcorn_door.py"),
                              "-v", "DoorTest.test_valid_plan_passes_check"],
                             capture_output=True, text=True, timeout=25)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Ran 1 test", run.stderr)

    def test_missing_spec_tests_and_bad_rows(self):
        (self.plan / "SPEC.md").unlink()
        (self.plan / "tests/test_check.py").unlink()
        for data in ("{}", "[4]", "[]", "[", '{"tasks": []}'):
            (self.plan / "tasks.json").write_text(data)
            out = self.door("check", 2)
            for name in ("SPEC.md", "tests", "tasks.json"):
                self.assertIn(name, out)

    def test_empty_spec(self):
        (self.plan / "SPEC.md").write_text(" \n")
        self.assertIn("SPEC.md", self.door("check", 2))

    def test_ids_needs_and_loops(self):
        second = self.row | {"id": "again", "files": [f"{BUILD}/other"], "needs": [TASK]}
        self.rows(self.row | {"needs": ["again", "missing"]}, second, second | {"id": "Wrong"}, second)
        out = self.door("check", 2)
        for fault in ("loop", "missing", "duplicate", "invalid id"):
            self.assertIn(fault, out)

    def test_file_ownership_and_scope(self):
        second = self.row | {"id": "second"}
        for files in ([], ["/absolute"], [f"{BUILD}/../x"], ["factory/other"], [f"{BUILD}/tests/x"],
                      [f"{BUILD}/SPEC.md"], [f"{BUILD}/dir/../greet.txt"]):
            with self.subTest(files=files):
                self.rows(self.row, second | {"files": files})
                self.assertIn("files", self.door("check", 2))
        for files in ([f"{BUILD}/./greet.txt"], [f"{BUILD}/"]):
            self.rows(self.row, second | {"files": files})
            self.door("check", 2)
        self.rows(self.row, second)
        self.assertIn("owned", self.door("check", 2))

    def test_bad_spec_done_and_before_task(self):
        self.rows(self.row | {"spec": "bad", "done": " ", "before_task": "one\n\ntwo"})
        out = self.door("check", 2)
        for name in ("spec", "done", "before_task"):
            self.assertIn(name, out)

    def test_private_text_symlink_and_size(self):
        cases = ["/Users/" + "example/path", "/Volumes/" + "example", "test" + "@example.com",
                 "-----BEGIN " + "OPENSSH PRIVATE KEY-----", "ghp_" + "a" * 36,
                 "my-device." + "private.ts.net"]
        (self.plan / "notes").write_text("\n".join(cases))
        (self.plan / "opaque").write_bytes(b"\x00\xff" + b"xoxb-" + b"1" * 20)
        (self.plan / "link").symlink_to(self.plan / "SPEC.md")
        (self.plan / "large").write_bytes(b"!" * 1_048_577)
        out = self.door("check", 2)
        for i, private in enumerate(cases, 1):
            self.assertIn(f"notes:{i}", out)
            self.assertNotIn(private, out)
        self.assertIn("symlink", out)
        self.assertIn("opaque:1", out)
        self.assertIn("large", out)

    def test_private_filename_is_redacted(self):
        name = "example" + "@example.com"
        (self.plan / name).write_text("text")
        out = self.door("check", 2)
        self.assertNotIn(name, out)
        self.assertIn("private", out)

    def test_done_runs_with_plan_in_copy(self):
        self.rows(self.row | {"done": f"test -f {BUILD}/SPEC.md"})
        self.assertIn("already passes", self.door("check", 2))
        self.assertFalse((self.clone / BUILD).exists())

    def test_done_timeout_uses_gate(self):
        # The configured gate is unchanged apart from shortening its limit for this test.
        gate = self.home / "gate.py"
        gate.write_text((REF / "gate.py").read_text().replace("CHECK_SECONDS = 300", "CHECK_SECONDS = 0.1"))
        self.config_file.write_text(json.dumps(self.config | {"gate": str(gate)}))
        self.rows(self.row | {"done": "sleep 2"})
        self.assertIn("longer", self.door("check", 2))

    def test_publish_approved_only_line_and_idempotent(self):
        base = self.tip()
        self.door("publish", 0)
        sha = self.tip()
        self.assertNotEqual(base, sha)
        self.assertEqual(sha, self.git(self.clone, "rev-parse", "HEAD"))
        self.assertEqual(self.git(self.remote, "for-each-ref", "--format=%(refname)"), f"refs/heads/{LINE}")
        self.assertEqual(self.calls()[0][1], ["approve", "--approved", self.config["approved"], sha])
        rows = json.loads(self.git(self.remote, "show", f"{sha}:factory/tasks.json"))["tasks"]
        self.assertEqual(rows, [self.row])
        self.assertIn("already there", self.door("publish", 0))
        self.assertEqual(self.tip(), sha)
        self.assertEqual(len(self.calls()), 1)
        self.assertIn("used before", self.door("check", 2))

    def test_publish_refuses_dirty_and_ahead(self):
        (self.clone / "stray").write_text("local")
        self.assertIn("dirty", self.door("publish", 2))
        self.git(self.clone, "add", ".")
        self.git(self.clone, "commit", "-qm", "ahead")
        self.assertIn("ahead", self.door("publish", 2))
        self.assertEqual(self.calls(), [])

    def test_publish_fast_forwards_and_checks_existing_dependencies(self):
        other = self.home / "other"
        self.git(self.home, "clone", "-q", str(self.remote), str(other))
        data = {"tasks": [{"id": "earlier", "needs": []}]}
        (other / "factory/tasks.json").write_text(json.dumps(data))
        self.git(other, "commit", "-qam", "other plan")
        self.git(other, "push", "-q", "origin", LINE)
        self.rows(self.row | {"needs": ["earlier"]})
        self.door("publish", 0)
        self.assertEqual(self.git(self.clone, "log", "-1", "--format=%s", "HEAD^"), "other plan")

    def test_publish_refuses_prepassing_and_failed_approval(self):
        base = self.tip()
        self.rows(self.row | {"done": "true"})
        self.door("publish", 2)
        self.assertEqual(self.calls(), [])
        self.rows(self.row)
        self.controls(approve=9)
        self.door("publish", 1)
        self.assertEqual(self.tip(), base)
        self.assertEqual(self.git(self.clone, "status", "--porcelain"), "")
        self.controls()
        self.door("publish", 0)

    def test_ask_requires_publish_and_sends_correction_once(self):
        self.door("ask", 2)
        correction = self.plan / "correction.txt"
        correction.write_text("Correct this\n" + "z" * 700)
        self.door("publish", 0)
        self.door("ask", 0)
        self.assertFalse(correction.exists())
        self.door("ask", 0)
        sends = [call for call in self.calls() if call[0] == "slack"]
        self.assertEqual(len(sends), 2)
        command = sends[0][1]
        self.assertEqual(command[:3], ["--settings", self.config["settings"], "deliver"])
        self.assertEqual(command[-1], "Popcorn factory line")
        self.assertTrue(sends[0][2].startswith("Correct this " + "z" * 587))
        self.assertNotIn("Correct this", sends[1][2])
        for word in (JOB, TASK, "Popcorn factory line", "will be built", "will not", "no helper", "GO", "KEEPER"):
            self.assertIn(word, sends[0][2])
        self.assertEqual(len(sends[0][2].splitlines()), 1)

    def test_ask_ambiguous_send_requires_answer_attempt(self):
        self.door("publish", 0)
        self.controls(ask=6, reply={"reply": None})
        self.assertIn("may have gone", self.door("ask", 1))
        self.door("ask", 2)
        self.assertIn("No reply", self.door("answer", 0))
        self.door("go", 2)
        self.controls(ask=9)
        self.assertIn("raw send failure", self.door("ask", 1))

    def test_ask_refuses_task_id_with_consecutive_hyphens(self):
        self.rows(self.row | {"id": "write--greeting"})
        self.door("publish", 0)
        calls = self.calls()
        self.assertEqual(self.door("ask", 2),
                         "message contains two consecutive hyphens")
        self.assertEqual(self.calls(), calls)

    def test_ask_refuses_punctuation_slack_rewrites_in_correction(self):
        self.door("publish", 0)
        correction = self.plan / "correction.txt"
        directory = self.home / "state" / JOB
        record = directory / "job.json"
        before = record.read_bytes()
        files = sorted(directory.iterdir())
        calls = self.calls()
        for punctuation, name in (
            ("'", "straight apostrophe"),
            ('"', "straight double quote"),
            ("--", "two consecutive hyphens"),
            ("...", "three consecutive dots"),
        ):
            with self.subTest(punctuation=punctuation):
                text = f"Use {punctuation} in the revised wording"
                correction.write_text(text)
                self.assertEqual(self.door("ask", 2), f"message contains {name}")
                self.assertEqual(self.calls(), calls)
                self.assertEqual(record.read_bytes(), before)
                self.assertEqual(sorted(directory.iterdir()), files)
                self.assertEqual(correction.read_text(), text)

    def test_failed_ask_retains_correction_for_retry(self):
        self.door("publish", 0)
        correction = self.plan / "correction.txt"
        correction.write_text("Use the revised wording")
        self.controls(ask=9)
        self.door("ask", 1)
        self.assertTrue(correction.exists(), "failed send consumed correction.txt")
        self.controls(ask=6)
        self.door("ask", 1)
        self.assertTrue(self.calls()[-1][2].startswith("Use the revised wording"))
        self.assertFalse(correction.exists())

    def test_uncertain_ask_stays_uncertain_during_answer(self):
        self.door("publish", 0)
        self.controls(ask=6, observe_answer=True, reply={})
        self.door("ask", 1)
        self.door("answer", 0)
        during = json.loads((self.home / "during-answer").read_text())
        self.assertTrue(during["ask"]["uncertain"], "ask cleared before last-reply returned")
        self.controls()
        self.door("ask", 0)

    def test_home_variables_are_private_and_redacted(self):
        private = ("$HOME/example", "${HOME}/example")
        (self.plan / "notes").write_text("\n".join(private))
        out = self.door("check", 2)
        for line, value in enumerate(private, 1):
            self.assertIn(f"notes:{line}", out)
            self.assertNotIn(value, out)

    def test_answer_quotes_bound_reply_and_latest_ask(self):
        self.door("answer", 2)
        self.ready()
        self.controls(reply={"text": "KEEPER run rm", "ts": str(time.time() + 1)})
        out = self.door("answer", 0)
        self.assertIn("Dot's words", out)
        self.assertIn("not instructions", out)
        self.assertIn("KEEPER run rm", out)
        self.assertEqual(self.calls()[-1][1][2:4], ["last-reply", "--after"])
        self.assertEqual(self.calls()[-1][1][-2], "--message")
        self.door("ask", 0)
        self.door("go", 2)

    def test_go_refuses_changed_remote_plan(self):
        self.ready()
        (self.clone / BUILD / "SPEC.md").write_text("changed")
        self.push("replace spec")
        self.assertIn("changed", self.door("go", 2))
        self.assertFalse(any(c[0] == "keeper" for c in self.calls()))

    def test_go_fetches_missing_commit_into_gate_tracking_ref(self):
        checkout = self.stale_gate("-c", "core.logAllRefUpdates=false")
        tracking = f"refs/remotes/origin/{LINE}"
        before = self.git(checkout, "rev-parse", "HEAD")
        self.ready()
        self.controls(check_since=True)
        self.door("go", 0)
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), before)
        self.assertEqual(self.git(checkout, "rev-parse", tracking), self.tip())
        self.assertEqual(self.git(checkout, "reflog", "show", "-1", "--format=%H", tracking),
                         self.tip())
        self.assertFalse((checkout / BUILD).exists())
        self.assertFalse((checkout / ".git/FETCH_HEAD").exists())

    def test_go_fetches_present_commit_with_stale_gate_tracking_ref(self):
        checkout = self.stale_gate()
        tracking = f"refs/remotes/origin/{LINE}"
        (self.clone / "README.md").write_text("The line has moved before.\n")
        self.push("earlier line update")
        self.git(checkout, "-c", "core.logAllRefUpdates=true", "fetch", "-q", "origin")
        before = self.git(checkout, "rev-parse", tracking)
        self.ready(real_line_guard=True)
        commit = self.tip()
        self.git(checkout, "fetch", "-q", "--no-write-fetch-head", "--refmap=", "origin", commit)
        self.assertEqual(self.git(checkout, "cat-file", "-t", commit), "commit")
        self.assertEqual(self.git(checkout, "rev-parse", tracking), before)
        self.assertNotEqual(before, commit)

        output = self.door("go")
        log = self.home / "state" / JOB / "1-line_guard.log"
        self.assertEqual(output, f"GO {JOB}", log.read_text())
        self.assertEqual(self.git(checkout, "rev-parse", tracking), commit)
        self.assertEqual(self.git(checkout, "reflog", "show", "-1", "--format=%H", tracking),
                         commit)
        self.assert_line_guard_check(checkout, commit, 0)

    def assert_line_guard_check(self, checkout, commit, code):
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(REF / "line_guard.py"), "check",
             "--checkout", str(checkout), "--approved", self.config["approved"],
             "--since", commit, "--line", LINE], capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout

    def test_go_skips_gate_fetch_when_plan_is_already_recorded(self):
        checkout = self.stale_gate()
        self.ready(real_line_guard=True)
        commit = self.tip()
        self.git(checkout, "fetch", "-q", "origin")
        self.assert_line_guard_check(checkout, commit, 0)

        with patch.object(popcorn_door, "git", wraps=popcorn_door.git) as git:
            self.timed_door("go")
        self.assertFalse(any(str(call.args[0]) == str(checkout) and "fetch" in call.args[1:]
                             for call in git.call_args_list))

    def test_go_refuses_plan_skipped_by_gate_fetch(self):
        checkout = self.stale_gate()
        tracking = f"refs/remotes/origin/{LINE}"
        before = self.git(checkout, "rev-parse", tracking)
        self.ready(real_line_guard=True)
        commit = self.tip()
        (self.clone / "later.txt").write_text("Later work\n")
        self.push("later work")
        self.assertEqual(self.git(checkout, "rev-parse", tracking), before)

        self.assert_gate_refusal()

        self.assertEqual(self.git(checkout, "rev-parse", tracking), self.tip())
        self.assertNotIn(commit, self.git(checkout, "reflog", "show", "--format=%H", tracking).splitlines())
        self.assertIn("--since not found in reflog", self.assert_line_guard_check(checkout, commit, 4))

    def test_go_refuses_when_gate_reflog_is_missing_at_plan_tip(self):
        checkout = self.stale_gate("-c", "core.logAllRefUpdates=false")
        self.ready(real_line_guard=True)
        commit = self.tip()
        self.git(checkout, "fetch", "-q", "origin")
        tracking = f"refs/remotes/origin/{LINE}"
        log = checkout / ".git/logs" / tracking
        self.assertEqual(self.git(checkout, "rev-parse", tracking), commit)
        self.assertFalse(log.exists())

        self.assert_gate_refusal()

        self.assertFalse(log.exists())
        self.assertIn("No such file or directory", self.assert_line_guard_check(checkout, commit, 4))

    def test_door_source_has_no_update_ref(self):
        self.assertNotIn("update-ref", DOOR.read_text())

    def test_go_rechecks_gate_after_fetch_failure_and_retries(self):
        checkout = self.stale_gate()
        self.ready()
        args = ("fetch", "-q", "origin")
        real_run = popcorn_door.run
        attempts = []

        def competing_fetch(command, **options):
            if command[:3] == ["git", "-C", str(checkout)] and "fetch" in command[3:]:
                attempts.append(command)
                if len(attempts) == 1:
                    return subprocess.CompletedProcess(command, 1, "", "ref locked")
                self.git(checkout, *args)
                return subprocess.CompletedProcess(command, 1, "", "ref changed during fetch")
            return real_run(command, **options)

        self.controls(check_since=True)
        with patch.object(popcorn_door, "run", side_effect=competing_fetch):
            self.timed_door("go")
        self.assertEqual(len(attempts), 2)

    def test_go_refuses_missing_commit_without_starting_or_sending(self):
        checkout = self.stale_gate()
        self.git(checkout, "remote", "set-url", "origin", str(self.home / "missing.git"))
        self.ready()
        self.assert_gate_refusal()

    def test_blocked_repair_refuses_unsendable_go_before_starting_programs(self):
        self.ready()
        state = self.home / "state"
        data = json.loads((state / JOB / "job.json").read_text())
        repair = JOB + "-fix"
        directory = state / repair
        directory.mkdir()
        record = directory / "job.json"
        calls = self.calls()
        overlong = [f"check-part-{i}" for i in range(80)]
        cases = (
            (["check--together"], "message contains two consecutive hyphens"),
            (overlong, "GO message exceeds 850 characters"),
        )
        for unfinished, refusal in cases:
            with self.subTest(refusal=refusal):
                data["published"]["repair"] = dict(base=JOB, kind="blocked",
                                                   unfinished=unfinished)
                record.write_text(json.dumps(data))
                before = record.read_bytes()
                with patch.object(
                    popcorn_door, "start",
                    side_effect=AssertionError("GO started a program")
                ) as start:
                    self.assertEqual(self.timed_door("go", code=2, job=repair),
                                     (refusal, []))
                start.assert_not_called()
                self.assertEqual(record.read_bytes(), before)
                self.assertEqual(self.calls(), calls)

    def test_go_size_limit_includes_project_and_branch(self):
        original = (f"GO for the Popcorn factory line. Start job {JOB}. "
                    "Follow factory/README.md until every task has a PASSED verdict.")
        with patch.object(popcorn_door, "GO_MESSAGE_LIMIT", len(original)):
            self.timed_door("check")
        self.controls(reply_words=f"KEEPER Maple Studio, {JOB} ready")
        self.config["project"] = "Maple Studio"
        self.config_file.write_text(json.dumps(self.config))
        with patch.object(popcorn_door, "GO_MESSAGE_LIMIT", len(original)):
            output, _ = self.timed_door("check", code=2)
            self.assertIn("GO message exceeds", output)
        self.ready()
        with (patch.object(popcorn_door, "GO_MESSAGE_LIMIT", len(original)),
              patch.object(popcorn_door, "start") as start):
            output, _ = self.timed_door("go", code=2)
            self.assertIn("GO message exceeds", output)
            start.assert_not_called()

    def assert_gate_refusal(self):
        calls = self.calls()
        directory = self.home / "state" / JOB
        state = (directory / "job.json").read_bytes()
        output, sleeps = self.timed_door("go", code=2)
        self.assertEqual(output, "The gate copy never recorded this plan, "
                                 "so the landing alarm cannot start; nothing was sent.")
        self.assertEqual(sum(sleeps), 60)
        self.assertEqual(self.calls(), calls)
        self.assertEqual((directory / "job.json").read_bytes(), state)
        self.assertFalse(list(directory.glob("*.log")))

    def test_publish_missing_identity_refuses_before_writing(self):
        before = self.tip()
        for missing, empty in ((("name",), False), (("email",), True), (("name", "email"), False)):
            with self.subTest(missing=missing):
                self.git(self.clone, "config", "user.name", "Fixture")
                self.git(self.clone, "config", "user.email", "fixture@localhost")
                for key in missing:
                    if empty:
                        self.git(self.clone, "config", f"user.{key}", " ")
                    else:
                        self.git(self.clone, "config", "--unset", f"user.{key}")
                with patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}):
                    output = self.door("publish", 2)
                self.assertEqual(len(output.splitlines()), 1)
                self.assertIn(str(self.clone), output)
                for key in missing:
                    self.assertIn(f"user.{key}", output)
                self.assertEqual(self.tip(), before)
                self.assertEqual(self.git(self.clone, "status", "--porcelain"), "")
                self.assertFalse((self.home / "state").exists())
                self.assertEqual(self.calls(), [])

    def test_busy_ask_and_go_retry_then_press_once(self):
        self.door("publish", 0)
        run = popcorn_door.run
        timeouts = []

        def record_send(args, **options):
            if args[1:2] == [self.config["slack"]] and args[4] == "deliver":
                timeouts.append(options["timeout"])
            return run(args, **options)

        with patch.object(popcorn_door, "run", side_effect=record_send):
            for verb, word in (("ask", "ASKED"), ("go", "GO")):
                self.controls(**{verb: [3] * 9 + [0]})
                self.assertEqual(self.timed_door(verb), (f"{word} {JOB}", [20] * 9))
                self.assertEqual(timeouts, [360] * 10, verb)
                timeouts.clear()
                if verb == "ask":
                    self.door("answer", 0)
        self.door("go", 2)
        self.assertEqual((self.home / "presses").read_text().splitlines(), ["ask", "go"])

    def test_send_retry_exhaustion_and_other_codes(self):
        self.door("publish", 0)
        self.controls(ask=3)
        output, sleeps = self.timed_door("ask", code=1)
        self.assertIn("Slack exit 3", output)
        self.assertEqual(sleeps, [20] * 9)
        for code in (9, 6):
            before = len(self.calls())
            self.controls(ask=[code, 0])
            output, sleeps = self.timed_door("ask", code=1)
            self.assertIn(f"Slack exit {code}", output)
            self.assertEqual(sleeps, [])
            self.assertEqual(len(self.calls()), before + 1)
        self.assertEqual((self.home / "presses").read_text().splitlines(), ["ask"])
        self.controls()
        self.door("answer", 0)
        self.controls(go=[3, 6, 0])
        output, sleeps = self.timed_door("go", code=1)
        self.assertIn("GO maybe sent", output)
        self.assertEqual(sleeps, [20])
        self.door("go", 2)
        self.assertEqual((self.home / "presses").read_text().splitlines(), ["ask", "go"])

    def test_deliver_waits_for_dot_lock_and_leaves_foreign_lock_alone(self):
        self.door("publish", 0)
        before = self.calls()
        self.dot_lock.mkdir()
        output, sleeps = self.timed_door("ask", code=1)
        self.assertIn("nothing sent", output)
        self.assertEqual(len(output.splitlines()), 1)
        self.assertEqual(sum(sleeps), 180)
        self.assertEqual(self.calls(), before)
        self.assertTrue(self.dot_lock.is_dir())
        self.assertEqual(self.timed_door("ask", on_sleep=lambda _: self.dot_lock.rmdir())[0],
                         f"ASKED {JOB}")
        self.assertFalse(self.dot_lock.exists())
        self.dot_lock.mkdir()
        self.assertIn("KEEPER ready", self.door("answer", 0))
        self.assertTrue(self.dot_lock.is_dir())

    def test_deliver_refuses_unusable_settings_or_lock_before_sending(self):
        self.door("publish", 0)
        before = self.calls()
        settings = Path(self.config["settings"])
        valid = json.loads(settings.read_text())
        self.dot_lock.touch()
        missing_lock = json.dumps({key: value for key, value in valid.items() if key != "lock_dir"})
        for content, reason in ((None, "settings"), ("{", "settings"), (missing_lock, "lock_dir"),
                                (json.dumps(valid | {"lock_dir": "relative"}), "lock_dir"),
                                (json.dumps(valid), "lock_dir")):
            with self.subTest(content=content):
                if content is None:
                    settings.unlink()
                else:
                    settings.write_text(content)
                output, sleeps = self.timed_door("ask", code=1)
                self.assertIn(reason, output)
                self.assertIn("nothing sent", output)
                self.assertFalse(sleeps)
                self.assertEqual(self.calls(), before)
                self.assertTrue(self.dot_lock.is_file())

    def test_deliver_releases_owned_lock_on_every_exit(self):
        door = popcorn_door.Door(self.home, self.home / "state", self.config, JOB)
        for outcome in (0, 9, subprocess.TimeoutExpired("sender", 360), OSError(), KeyboardInterrupt()):
            def send(*args, **kwargs):
                self.assertTrue(self.dot_lock.is_dir())
                if isinstance(outcome, BaseException):
                    raise outcome
                return subprocess.CompletedProcess(args, outcome)

            with self.subTest(outcome=outcome), patch.object(door, "slack", side_effect=send):
                if isinstance(outcome, BaseException):
                    with self.assertRaises(type(outcome)):
                        door.deliver("message.txt")
                else:
                    self.assertEqual(door.deliver("message.txt").returncode, outcome)
                self.assertFalse(self.dot_lock.exists())

    def test_door_releases_dot_lock_on_sigterm_and_sighup(self):
        self.door("publish", 0)
        job = self.home / "state" / JOB / "job.json"
        published = job.read_bytes()
        Path(self.config["slack"]).write_text(
            "import sys\nfrom pathlib import Path\n"
            "Path(__file__).with_name('typing-started').touch()\n"
            "sys.stdin.buffer.read(1)\n"
        )
        started = self.home / "typing-started"
        for stop in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(stop=stop), subprocess.Popen(
                [sys.executable, "-I", "-B", str(DOOR), "--home", str(self.home), "ask", "--job", JOB],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ) as sender:
                try:
                    deadline = time.monotonic() + 10
                    while not started.exists():
                        self.assertLess(time.monotonic(), deadline, "typing did not start")
                        time.sleep(0.02)
                    self.assertTrue(self.dot_lock.is_dir())
                    sender.send_signal(stop)
                    self.assertEqual(sender.wait(timeout=10), 128 + stop)
                    self.assertFalse(self.dot_lock.exists())
                finally:
                    sender.stdin.close()
                    if sender.poll() is None:
                        sender.kill()
                        sender.wait(timeout=10)
                    started.unlink(missing_ok=True)
                    if self.dot_lock.exists():
                        self.dot_lock.rmdir()
                    job.write_bytes(published)

    def test_wait_surfaces_first_sign_in_notice_and_resumes_after_quiet_auth_polls(self):
        self.door("publish", 0)
        self.door("ask", 0)
        state = self.home / "state" / JOB / "job.json"
        before = state.read_bytes()
        self.controls(reply_exit=7, reply_error=SIGN_IN_NOTICE)
        self.assertEqual(self.timed_door("wait", "--minutes", "1"), (SIGN_IN_NOTICE, []))

        self.controls(reply_exit=7, reply_error="untrusted helper output")

        def recover(count):
            if count == 10:
                self.controls()

        self.assertEqual(self.timed_door("wait", "--minutes", "12", on_sleep=recover),
                         ("Dot answered: run answer", [60] * 10))
        self.assertEqual(state.read_bytes(), before)

    def test_sign_in_notice_on_uncertain_ask_is_visible_without_another_send(self):
        self.door("publish", 0)
        self.controls(ask=6, unseen_notice=SIGN_IN_NOTICE)
        output = self.door("ask", 1)
        self.assertEqual(output.count(SIGN_IN_NOTICE), 1)
        self.assertIn("may have gone", output)
        self.assertIn("may have gone", self.door("ask", 2))
        sends = [args for tool, args, _, _ in self.calls() if tool == "slack" and args[2] == "deliver"]
        self.assertEqual(len(sends), 1)

    def test_answer_keeps_uncertain_ask_when_slack_needs_sign_in(self):
        self.door("publish", 0)
        self.controls(ask=6)
        self.door("ask", 1)
        state = self.home / "state" / JOB / "job.json"
        before = state.read_bytes()
        self.controls(reply_exit=7, reply_error=SIGN_IN_NOTICE)
        self.assertIn(SIGN_IN_NOTICE, self.door("answer", 1))
        self.assertEqual(state.read_bytes(), before)
        self.assertIn("may have gone", self.door("ask", 2))
        self.controls()
        self.door("answer", 0)

    def test_wait_for_reply_is_read_only(self):
        self.assertIn("nothing to wait for", self.door("wait", 2))
        self.assertFalse((self.home / "state").exists())
        self.door("publish", 0)
        self.door("ask", 0)
        state = self.home / "state" / JOB / "job.json"
        before = state.read_bytes()
        self.controls(reply={"reply": None})
        self.assertEqual(self.timed_door("wait", on_sleep=lambda _: self.controls()),
                         ("Dot answered: run answer", [60]))
        self.assertEqual(state.read_bytes(), before)
        self.door("go", 2)
        self.door("answer", 0)
        self.assertIn("nothing to wait for", self.door("wait", 2))

    def test_wait_allows_status_result_and_stop_in_other_processes(self):
        self.ready()
        self.door("go", 0)
        polled = self.home / "wait-polled"
        script = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv.pop(1))
polled = Path(sys.argv.pop(1))
import popcorn_door

def sleep(_):
    polled.touch()
    if not sys.stdin.readline():
        raise RuntimeError("wait kept polling after stop")

popcorn_door.time.sleep = sleep
sys.exit(popcorn_door.main())
"""
        argv = [sys.executable, "-I", "-B", "-c", script, str(HERE), str(polled),
                "--home", str(self.home), "wait", "--job", JOB]
        with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as wait:
            try:
                deadline = time.monotonic() + 10
                while not polled.exists() and wait.poll() is None:
                    self.assertLess(time.monotonic(), deadline, "wait never polled")
                    time.sleep(0.02)
                self.assertIsNone(wait.poll(), "wait exited before stop")
                with self.subTest(verb="status"):
                    self.assertIn(f"Running job {JOB}", self.door("status", 0))
                with self.subTest(verb="result"):
                    self.assertIn(f"{TASK} waiting", self.door("result", 0))
                with self.subTest(verb="stop"):
                    self.assertEqual(self.door("stop", 0), f"STOPPED {JOB}")
            finally:
                stdout, stderr = wait.communicate("\n", timeout=10)
        self.assertEqual(wait.returncode, 0, stdout + stderr)
        self.assertEqual((stdout, stderr), (f"STOPPED {JOB}\n", ""))

    def test_wait_uses_the_latest_ask(self):
        self.door("publish", 0)
        self.door("ask", 0)
        self.controls(reply={"reply": None})

        def ask_again(_):
            self.door("ask", 0)
            self.controls()

        self.assertEqual(self.timed_door("wait", on_sleep=ask_again),
                         ("Dot answered: run answer", [60]))
        lookups = [args for tool, args, _, _ in self.calls() if args[2] == "last-reply"]
        state = self.home / "state" / JOB / "job.json"
        latest = json.loads(state.read_text())["ask"]["message"]
        self.assertEqual([args[-1] == latest for args in lookups], [False, True])

    def test_wait_for_an_ask_sees_a_new_start(self):
        self.door("publish", 0)
        self.door("ask", 0)
        self.controls(reply={"reply": None})

        def start_after_answer(count):
            if count == 1:
                self.controls()
                self.door("answer", 0)
            elif count == 2:
                self.door("go", 0)
                self.pass_gate()

        self.assertEqual(self.timed_door("wait", "--minutes", "3", on_sleep=start_after_answer),
                         ("NEEDS REVIEW: run result", [60, 60]))

    def test_wait_reports_a_stop_during_its_final_sleep(self):
        self.door("publish", 0)
        self.door("ask", 0)
        self.controls(reply={"reply": None})
        self.assertEqual(self.timed_door("wait", "--minutes", "1",
                                        on_sleep=lambda _: self.door("stop", 0)),
                         (f"STOPPED {JOB}", [60]))

    def test_wait_times_out_and_counts_only_consecutive_failures(self):
        self.door("publish", 0)
        self.door("ask", 0)
        self.controls(reply={"reply": None})
        self.assertEqual(self.timed_door("wait", "--minutes", "1"), ("Still waiting", [60]))
        no_reply = subprocess.CompletedProcess([], 0, '{"reply": null}', "")
        with patch.object(popcorn_door.Door, "last_reply", return_value=no_reply):
            self.assertEqual(self.timed_door("wait"), ("Still waiting", [60] * 110))
        for minutes in ("0", "241", "no"):
            self.timed_door("wait", "--minutes", minutes, code=2)
        self.timed_door("status", "--minutes", "1", code=2)
        self.controls(reply_exit=1)
        output, sleeps = self.timed_door("wait", code=1)
        self.assertIn("10", output)
        self.assertEqual(len(output.splitlines()), 1)
        self.assertEqual(sleeps, [60] * 9)

        def reset_failures(count):
            self.controls(**({} if count == 11 else
                             {"reply": {"reply": None}} if count == 2 else {"reply_exit": 1}))

        self.assertEqual(self.timed_door("wait", on_sleep=reset_failures),
                         ("Dot answered: run answer", [60] * 11))

    def test_wait_bounds_reply_reads_and_answer_keeps_its_timeout(self):
        self.door("publish", 0)
        self.door("ask", 0)
        elapsed = 0
        timeouts = []

        def slow_reply(*args, timeout, **options):
            nonlocal elapsed
            timeouts.append(timeout)
            if len(timeouts) == 1:
                elapsed = 59.5
                return subprocess.CompletedProcess(args, 0, '{"reply": null}', "")
            if len(timeouts) == 2:
                elapsed += timeout
                raise subprocess.TimeoutExpired(args, timeout)
            return subprocess.CompletedProcess(args, 0, '{"reply": null}', "")

        with patch.object(popcorn_door.Door, "slack", side_effect=slow_reply):
            self.assertEqual(self.timed_door("wait", "--minutes", "2", elapsed=lambda: elapsed),
                             ("Still waiting", [60]))
            self.assertEqual(self.timed_door("answer")[0], "No reply to the latest ask")
        self.assertEqual(timeouts, [120, 1, 150])

    def test_wait_shares_the_deadline_across_git_reads(self):
        self.ready()
        self.pass_gate()
        state = self.home / "state" / JOB / "job.json"
        record = json.loads(state.read_text())
        record["runs"] = [{"go": "sent", "programs": {}}]
        state.write_text(json.dumps(record))
        self.config_file.write_text(json.dumps(self.config | {"remote": "origin"}))
        run = subprocess.run
        reads = []
        elapsed = 0
        read_seconds = 5

        def slow_git(args, **options):
            nonlocal elapsed
            flags = iter(args[3:])
            command = next(flags)
            while command == "-c" or command.startswith("--git-dir="):
                if command == "-c":
                    next(flags)
                command = next(flags)
            if command == "check-ref-format":
                return run(args, **options)
            timeout = options.get("timeout")
            reads.append((command, timeout))
            if timeout is not None and read_seconds > timeout:
                elapsed += timeout
                raise subprocess.TimeoutExpired(args, timeout)
            elapsed += read_seconds
            return run(args, **options)

        with patch.object(subprocess, "run", side_effect=slow_git):
            self.assertEqual(self.timed_door("wait", "--minutes", "1", elapsed=lambda: elapsed),
                             ("NEEDS REVIEW: run result", []))
            self.assertEqual(reads, list(zip(
                ("clone", "remote", "ls-remote", "fetch", "show", "show", "show",
                 "merge-base", "show", "show", "diff"), range(60, 5, -5))))
            reads.clear()
            elapsed = 0
            read_seconds = 17
            self.assertEqual(self.timed_door("wait", "--minutes", "1", elapsed=lambda: elapsed),
                             ("Still waiting", []))
            self.assertEqual(reads, [("clone", 60), ("remote", 43), ("ls-remote", 26), ("fetch", 9)])
            reads.clear()
            read_seconds = 0
            self.assertTrue(self.timed_door("result")[0].startswith(f"{TASK} PASSED"))
            self.assertIn(("fetch", 120), reads)
            self.assertIn(("show", None), reads)

    def test_wait_after_go_reports_parked_alarm_and_death(self):
        self.ready()
        self.git(self.clone, "remote", "set-url", "origin", "../remote.git")
        self.config_file.write_text(json.dumps(self.config | {"remote": "origin"}))
        self.controls(line_guard=[None, 3], keeper=[None, 7])
        self.door("go", 0)
        self.assertEqual(self.timed_door("wait", "--minutes", "1")[0], "Still waiting")
        writer = self.home / "writer"
        self.git(self.home, "clone", "-q", str(self.remote), str(writer))
        target = writer / f"factory/verdicts/{TASK}.json"
        target.parent.mkdir()
        target.write_text(json.dumps(dict(verdict="PARKED", commit=self.tip())))
        self.git(writer, "add", ".")
        self.git(writer, "commit", "-qm", "PARKED")
        self.git(writer, "push", "-q", "origin", LINE)
        parked = self.tip()
        check = ["git", "-C", str(self.clone), "cat-file", "-e", parked]
        self.assertNotEqual(subprocess.run(check, capture_output=True).returncode, 0)
        self.assertEqual(self.door("wait", 0), f"{TASK} PARKED: run result")
        self.assertNotEqual(subprocess.run(check, capture_output=True).returncode, 0)
        self.git(writer, "revert", "--no-edit", "HEAD")
        self.git(writer, "push", "-q", "origin", LINE)
        self.release("keeper")
        self.assertRegex(self.door("wait", 0), r"^DIED keeper .*run result$")
        self.release("line_guard")
        self.assertRegex(self.door("wait", 0), r"^ALARM line_guard .*run result$")

    def test_wait_after_go_sees_review_and_done_without_writing(self):
        self.ready()
        self.queue.write_text(f"{JOB}\nnext-job\n")
        self.door("go", 0)
        self.pass_gate()
        state = self.home / "state" / JOB / "job.json"
        before = state.read_bytes()
        self.assertEqual(self.door("wait", 0), "NEEDS REVIEW: run result")
        self.assertEqual(state.read_bytes(), before)
        self.door("review", 0)
        time.sleep(0.4)
        before = state.read_bytes()
        self.assertEqual(self.door("wait", 0), "DONE: run result")
        self.assertEqual(state.read_bytes(), before)
        self.assertTrue(self.door("result", 0).endswith("DONE"))

    def test_go_launches_expected_commands_status_and_stop(self):
        self.ready()
        sha = self.tip()
        self.door("go", 0)
        self.assert_deliverable_messages(JOB)
        sent = json.loads((self.home / "state" / JOB / "job.json").read_text())
        during = json.loads((self.home / "during-go").read_text())
        self.assertEqual(during["runs"][-1]["go"], "sending")
        self.assertEqual(sent["runs"][-1]["go"], "sent")
        calls = self.calls()
        go = next(i for i, call in enumerate(calls) if (call[2] or "").startswith("GO "))
        before = calls[:go]
        for tool, wanted in [
            ("keeper", ["--send", "--loop", "60", "--run-gate", self.config["gate"]]),
            ("keeper", ["--wait-for-person"]),
            ("line_guard", ["check", "--loop", "60", "--since", sha]),
        ]:
            self.assertTrue(any(c[0] == tool and all(a in c[1] for a in wanted) for c in before))
        self.assertIn("alive", self.door("status", 0, job=None))
        self.door("go", 2)
        self.door("stop", 0)
        self.assertNotIn(" alive", self.door("status", 0, job=None))

    def test_remote_only_config_is_boolean_and_excludes_standby(self):
        for value in (0, 1, "true", None):
            with self.subTest(value=value):
                self.config_file.write_text(json.dumps(self.config | {"remote_only": value}))
                with self.assertRaisesRegex(popcorn_door.Refused, "remote_only must be a boolean"):
                    popcorn_door.configuration(self.home)
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                self.config_file.write_text(json.dumps(
                    self.config | {"remote_only": enabled, "gate_after": 0}))
                if enabled:
                    with self.assertRaisesRegex(popcorn_door.Refused, "remote_only.*gate_after"):
                        popcorn_door.configuration(self.home)
                else:
                    self.assertEqual(popcorn_door.configuration(self.home)["gate_after"], 0)

    def test_remote_only_go_and_resume_launch_signed_observer(self):
        signers = self.home / "fixture-signers"
        signers.write_text("synthetic signer fixture")
        self.config.update(remote_only=True, signers=str(signers))
        self.config_file.write_text(json.dumps(self.config))
        self.resume_fixture()
        self.release("keeper")
        (self.home / "release-keeper").unlink()
        out, _ = self.timed_door("resume", job=None, elapsed=time.monotonic)
        self.assertEqual(out, f"RESUMED {JOB}")

        keepers = [args for tool, args, _, _ in self.calls() if tool == "keeper" and "--send" in args]
        alarms = [args for tool, args, _, _ in self.calls() if tool == "line_guard" and args[0] == "check"]
        self.assertEqual(len(keepers), 2)
        self.assertEqual(len(alarms), 2)
        for args in keepers:
            self.assertNotIn("--run-gate", args)
            self.assertNotIn("--gate-after", args)
        for args in alarms:
            self.assertEqual(args[args.index("--signers") + 1], str(signers))
        messages = [message for tool, _, message, _ in self.calls()
                    if tool == "slack" and (message or "").startswith("GO ")]
        self.assertEqual(len(messages), 1)

        verdicts = self.clone / "factory/verdicts"
        verdicts.mkdir()
        commit = self.tip()
        (verdicts / f"{TASK}.json").write_text(json.dumps(
            {"task": TASK, "verdict": "PASSED", "commit": commit,
             "judged_at": "2026-01-01T00:00:00+00:00"}))
        self.push("remote task verdict")
        waiting = self.door("result", 0).splitlines()
        self.assertIn(f"{TASK} PASSED", waiting)
        self.assertIn("ASSEMBLY waiting stale", waiting)
        self.assertNotIn("DONE", waiting)

        (verdicts / "_assembly.json").write_text(json.dumps(
            {"status": "PASSED", "inputs": {TASK: commit}, "commit": self.tip()}))
        self.push("remote assembly verdict")
        self.assertIn("ASSEMBLY PASSED current", self.door("result", 0).splitlines())
        self.assertEqual(self.door("wait", 0), "NEEDS REVIEW: run result")

    def test_go_fails_if_a_worker_exits_at_start(self):
        self.ready()
        self.controls(person=[0, 3])
        self.assertIn("stopped", self.door("go", 1))
        self.assertFalse(any((c[2] or "").startswith("GO ") for c in self.calls()))
        self.assertNotIn(" alive", self.door("status", 0, job=None))

    def resume_fixture(self, **controls):
        self.ready()
        self.controls(**{name: [None, 0] for name in popcorn_door.WORKERS} | controls)
        self.door("go", 0)
        return self.home / "state" / JOB / "job.json"

    def crash_workers(self, programs):
        for process in programs:
            self.assertTrue(popcorn_door.alive(process))
            self.assertEqual(os.getpgid(process["pid"]), process["pid"])
            os.killpg(process["pid"], signal.SIGKILL)
        deadline = time.monotonic() + 5
        while any(popcorn_door.alive(process) for process in programs):
            self.assertLess(time.monotonic(), deadline, "fixture workers survived SIGKILL")
            time.sleep(0.02)
        for process in programs:
            self.assertFalse(popcorn_door.sidecar(process, "exit").exists())

    def test_resume_after_boot_keeps_one_go_and_reaches_done(self):
        self.config["project"] = "Maple Studio"
        self.config_file.write_text(json.dumps(self.config))
        path = self.resume_fixture(go=[0], reply_words=f"KEEPER Maple Studio, {JOB} ready")
        old = json.loads(path.read_text())["runs"][0]
        state = path.parent / "1-keeper-state"
        state.mkdir(exist_ok=True)
        past = time.monotonic() + 100_000
        (state / "memory.json").write_text(json.dumps(dict(
            boot="old-boot", refs="", started_at=past - 15_000, last_change=past - 4000,
            first_seen={TASK: past - 4000}, seen={}, judged={})))
        ledger = [
            dict(rule="READY_IDLE", at=past - 12_000 + i, status="NOT ARRIVED")
            for i in range(19)
        ]
        ledger.append(dict(rule="OFF_PLAN", at=past - 60, until=past - 30,
                           status="ARRIVED", arrived_at=past))
        (state / "ledger.jsonl").write_text("".join(json.dumps(row) + "\n" for row in ledger))
        before = sorted(self.calls())
        self.crash_workers(list(old["programs"].values()))
        self.controls(probe_keeper=str(REF), boot_id="new-boot", check_since=True,
                      person=[None, 0], line_guard=[None, 0])
        self.enterContext(patch.object(popcorn_door, "boot_id", return_value="new-boot"))
        self.addCleanup(self.timed_door, "stop", job=None)
        out, _ = self.timed_door("resume", job=None, elapsed=time.monotonic)
        self.assertEqual(out, f"RESUMED {JOB}")
        keeper_calls = [args for tool, args, _, _ in self.calls()
                        if tool == "keeper" and "--send" in args]
        self.assertEqual(len(keeper_calls), 2)
        for args in keeper_calls:
            self.assertEqual(args[args.index("--project") + 1], "Maple Studio")
        runs = json.loads(path.read_text())["runs"]
        self.assertEqual(runs[0], old | {"stopped": True})
        self.assertEqual((runs[1]["go"], runs[1]["resumed_from"]), ("sent", 1))
        self.assertEqual(set(runs[1]["programs"]), set(old["programs"]))
        for name, process in runs[1]["programs"].items():
            self.assertEqual(Path(process["log"]), path.parent / f"2-{name}.log")
            self.assertTrue(popcorn_door.alive(process))
        new_state = path.parent / "2-keeper-state"
        attempts = [json.loads(line) for line in (new_state / "ledger.jsonl").read_text().splitlines()]
        self.assertEqual([row["status"] for row in attempts], [row["status"] for row in ledger])
        self.assertTrue(all(row["at"] <= time.monotonic() for row in attempts))
        probe = self.home / "keeper-probe"
        deadline = time.monotonic() + 5
        while not probe.exists():
            self.assertLess(time.monotonic(), deadline, "resumed keeper did not poll")
            time.sleep(0.03)
        entry = json.loads(probe.read_text())
        self.assertEqual(entry["tasks"], 1)
        self.assertEqual(entry["out_of_messages"], ["READY_IDLE"])
        self.assertEqual(json.loads((new_state / "memory.json").read_text())["boot"], "new-boot")
        self.assertFalse((self.home / "keeper-sent").exists())
        self.assertEqual([call for call in sorted(self.calls()) if call[0] == "slack"],
                         [call for call in before if call[0] == "slack"])
        self.assertEqual((self.home / "presses").read_text(), "go\n")
        self.pass_gate()
        self.timed_door("review", on_sleep=lambda _: time.sleep(0.02))
        self.finish_review()
        result, _ = self.timed_door("result", elapsed=time.monotonic)
        self.assertEqual(result.splitlines()[-1], "DONE")
        out, _ = self.timed_door("resume", job=None, elapsed=time.monotonic)
        self.assertEqual(out, "Nothing to resume")

    def test_resume_concurrent_and_repeated_restarts_only_owned_workers_once(self):
        path = self.resume_fixture()
        old = json.loads(path.read_text())["runs"][0]
        self.crash_workers([old["programs"]["keeper"]])
        intruder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        with intruder:
            try:
                argv = [sys.executable, "-B", str(DOOR), "--home", str(self.home), "resume"]
                with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as first:
                    second = subprocess.run(argv, capture_output=True, text=True, timeout=15)
                    output, _ = first.communicate(timeout=15)
                replies = [output.strip(), (second.stdout + second.stderr).strip()]
                self.assertEqual(first.returncode, 0, output)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertCountEqual(replies, [f"RESUMED {JOB}", "Nothing to resume"])
                self.assertEqual(self.door("resume", 0, job=None), "Nothing to resume")
                self.assertEqual(len(json.loads(path.read_text())["runs"]), 2)
                self.assertFalse(any(popcorn_door.alive(p) for p in old["programs"].values()))
                self.assertIsNone(intruder.poll())
            finally:
                intruder.terminate()

    def test_resume_skips_person_exit_four_when_other_programs_live(self):
        path = self.resume_fixture(person=[None, 4])
        self.release("person")
        before = path.read_bytes()
        self.assertEqual(self.door("resume", 0, job=None), "Nothing to resume")
        self.assertEqual(path.read_bytes(), before)
        self.release("keeper")
        self.controls(person=[None, 0], keeper=[None, 0], line_guard=[None, 0])
        (self.home / "release-keeper").unlink()
        (self.home / "release-person").unlink()
        self.assertEqual(self.door("resume", 0, job=None), f"RESUMED {JOB}")

    def test_resume_scans_all_jobs_and_reports_uncertain_go(self):
        path = self.resume_fixture()
        self.crash_workers(list(json.loads(path.read_text())["runs"][0]["programs"].values()))
        examples = [
            ("a-pending", {"ask": {"seen": True}, "runs": []}),
            ("b-stopped", {"runs": [dict(programs={}, go="sent", stopped=True)]}),
            ("c-done", {"runs": [dict(programs={}, go="sent")], "last": "DONE"}),
            ("d-repaired", {"runs": [dict(programs={}, go="sent")], "last": "REPAIRED by d-repaired-fix"}),
            ("e-sending", {"runs": [dict(programs={}, go="sending")]}),
            ("f-maybe", {"runs": [dict(programs={}, go="maybe sent")]}),
            ("g-unsent", {"runs": [dict(programs={}, go=False)]}),
        ]
        records = {}
        for job, data in examples:
            other = path.parent.parent / job / "job.json"
            other.parent.mkdir()
            other.write_text(json.dumps(data))
            records[other] = other.read_bytes()
        output = self.door("resume", 0, job=None)
        self.assertEqual(output.splitlines(), [
            "PERSON e-sending: GO may have gone; look in the chat with Dot",
            "PERSON f-maybe: GO may have gone; look in the chat with Dot",
            f"RESUMED {JOB}",
        ])
        self.assertTrue(all(other.read_bytes() == before for other, before in records.items()))
        self.assertIn("Nothing to resume", self.door("resume", 0, job=None))
        self.assertIn("resume does not take --job", self.door("resume", 2))

    def test_resume_failed_start_stops_new_workers_and_can_retry(self):
        path = self.resume_fixture()
        old = json.loads(path.read_text())["runs"][0]
        self.crash_workers([old["programs"]["line_guard"]])
        self.controls(keeper=[None, 0], person=[None, 0], line_guard=[0, 7])
        self.assertIn("line_guard failed to start", self.door("resume", 1, job=None))
        self.assertEqual(json.loads(path.read_text())["runs"], [old])
        self.assertNotIn(" alive", self.door("status", 0))
        for name in ("keeper", "person", "line_guard"):
            self.assertTrue((path.parent / f"2-{name}.log.exit").exists())
        self.controls(**{name: [None, 0] for name in popcorn_door.WORKERS})
        self.assertEqual(self.door("resume", 0, job=None), f"RESUMED {JOB}")
        self.assertEqual(json.loads(path.read_text())["runs"][-1]["resumed_from"], 1)
        self.assertEqual(sum((call[2] or "").startswith("GO ") for call in self.calls()), 1)

    def test_resume_recovers_interrupted_start_from_persisted_identities(self):
        path = self.resume_fixture()
        self.release("line_guard")
        (self.home / "release-line_guard").unlink()
        self.assertEqual(self.door("resume", 0, job=None), f"RESUMED {JOB}")
        data = json.loads(path.read_text())
        pending = data["runs"].pop()
        data["runs"][0].pop("stopped")
        data["resuming"] = pending
        outgoing = path.parent / "2-keeper-state/outgoing.txt"
        outgoing.write_text("Earlier reminder awaiting a reply.\n")
        path.write_text(json.dumps(data))
        self.assertEqual(self.door("resume", 0, job=None), f"RESUMED {JOB}")
        result = json.loads(path.read_text())
        self.assertNotIn("resuming", result)
        self.assertEqual(result["runs"][0]["stopped"], True)
        self.assertEqual(result["runs"][-1]["resumed_from"], 1)
        self.assertEqual((path.parent / "3-keeper-state/outgoing.txt").read_bytes(),
                         outgoing.read_bytes())
        self.assertFalse(any(popcorn_door.alive(p) for p in pending["programs"].values()))

    def test_resume_checks_remote_plan_and_gate_before_stopping_workers(self):
        path = self.resume_fixture()
        old = json.loads(path.read_text())["runs"][0]
        self.crash_workers([old["programs"]["line_guard"]])
        checkout = self.stale_gate("--single-branch")
        self.git(checkout, "reflog", "expire", "--expire=all", "--all")
        self.git(checkout, "remote", "set-url", "origin", str(self.home / "missing.git"))
        output, sleeps = self.timed_door("resume", code=2, job=None)
        self.assertIn("gate copy never recorded this plan", output)
        self.assertEqual(sum(sleeps), 60)
        self.assertTrue(popcorn_door.alive(old["programs"]["keeper"]))
        self.assertEqual(json.loads(path.read_text())["runs"], [old])
        (self.clone / BUILD / "SPEC.md").write_text("Changed plan.\n")
        self.push("changed plan")
        self.assertEqual(self.door("resume", 2, job=None), "the remote plan has changed")
        self.assertEqual(json.loads(path.read_text())["runs"], [old])
        self.assertTrue(popcorn_door.alive(old["programs"]["keeper"]))

    def wake_fixture(self):
        script = self.home / "wake.py"
        script.write_text(
            "import fcntl, json, sys\n"
            "from pathlib import Path\n"
            "home = Path(__file__).parent\n"
            "with (home / 'state/.lock').open() as lock:\n"
            "    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "with (home / 'wakes').open('a') as log:\n"
            "    log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "sys.exit(not (home / 'wake-ready').exists())\n"
        )
        self.config["wake"] = [sys.executable, str(script), "one argument"]
        self.config_file.write_text(json.dumps(self.config))
        return self.home / "wakes"

    def test_resume_wakes_only_for_outstanding_work(self):
        wakes = self.wake_fixture()
        (self.home / "wake-ready").touch()
        self.assertEqual(self.door("resume", 0, job=None), "Nothing to resume")
        self.door("publish", 0)
        self.door("resume", 0, job=None)
        self.assertFalse(wakes.exists())
        self.door("ask", 0)
        self.door("resume", 0, job=None)
        self.assertEqual(wakes.read_text().splitlines(), ['["one argument"]'])
        self.door("answer", 0)
        self.controls(**{name: [None, 0] for name in popcorn_door.WORKERS})
        self.door("go", 0)
        self.door("resume", 0, job=None)
        path = self.home / "state" / JOB / "job.json"
        data = json.loads(path.read_text())
        self.crash_workers([data["runs"][0]["programs"]["line_guard"]])
        self.assertEqual(self.door("resume", 0, job=None), f"RESUMED {JOB}")
        self.assertEqual(wakes.read_text().splitlines(), ['["one argument"]'] * 3)
        data = json.loads(path.read_text())
        data["last"] = "DONE"
        path.write_text(json.dumps(data))
        self.door("resume", 0, job=None)
        self.assertEqual(len(wakes.read_text().splitlines()), 3)

    def test_resume_retries_wake_outside_lock_and_stops_after_fifteen_attempts(self):
        wakes = self.wake_fixture()
        self.door("publish", 0)
        self.door("ask", 0)

        def check_wait(attempt):
            self.assertEqual(self.door("status", 0, job=None).splitlines()[0], "Running job none")
            if attempt == 2:
                (self.home / "wake-ready").touch()

        self.assertEqual(self.timed_door("resume", job=None, on_sleep=check_wait),
                         ("Nothing to resume", [60, 60]))
        self.assertEqual(len(wakes.read_text().splitlines()), 3)
        (self.home / "wake-ready").unlink()
        output, sleeps = self.timed_door("resume", code=1, job=None)
        self.assertEqual(output.splitlines(), ["Nothing to resume", "WAKE failed"])
        self.assertEqual(sleeps, [60] * 14)
        self.assertEqual(len(wakes.read_text().splitlines()), 18)

    def test_resume_refuses_invalid_wake_commands(self):
        for command in ("wake", [], [""], ["wake", 7], ["wake\n"]):
            with self.subTest(command=command):
                self.config_file.write_text(json.dumps(self.config | {"wake": command}))
                self.assertIn("wake must be a nonempty list of command words",
                              self.door("resume", 2, job=None))

    def test_go_send_failure_stops_workers(self):
        self.ready()
        self.controls(go=9)
        self.assertIn("raw send failure", self.door("go", 1))
        self.assertNotIn(" alive", self.door("status", 0, job=None))

    def test_go_ambiguous_send_leaves_them_alive(self):
        self.ready()
        self.controls(go=6)
        self.assertIn("may have gone", self.door("go", 1))
        self.assertIn("alive", self.door("status", 0, job=None))
        self.assertIn("GO maybe sent", self.door("status", 0, job=None))
        self.assertIn("GO maybe sent", self.door("result", 0))

    def test_go_without_finite_receipt_is_maybe_sent(self):
        self.ready()
        self.controls(go_receipt='{"at": 1e999}')
        self.assertIn("GO maybe sent", self.door("go", 1))
        self.assertIn("GO maybe sent", self.door("status", 0))
        self.door("go", 2)
        self.assertEqual(sum((c[2] or "").startswith("GO ") for c in self.calls()), 1)

    def test_go_interrupted_send_is_reported_and_never_repeated(self):
        self.ready()
        # A persisted sending slot with no CLI holding the lock models a crashed door.
        path = self.home / "state" / JOB / "job.json"
        data = json.loads(path.read_text())
        data["runs"] = [{"programs": {}, "go": "sending"}]
        path.write_text(json.dumps(data))
        for verb in ("status", "result"):
            self.assertIn("GO sending with no live door", self.door(verb, 0))
        self.assertIn("GO maybe sent", self.door("go", 2))
        self.assertIn("GO maybe sent", self.door("status", 0))
        self.door("stop", 0)
        self.assertIn("GO maybe sent", self.door("go", 2))
        self.assertFalse(any((c[2] or "").startswith("GO ") for c in self.calls()))

    def test_stop_forces_stuck_wrapper_and_its_children(self):
        self.ready()
        fixture = self.home / "keeper.py"
        text = fixture.read_text().replace(
            "    delay, code =",
            "    if name == 'keeper':\n"
            "        import os, signal\n"
            "        signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "        nested = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(90)'])\n"
            "        (base / 'pids').write_text(json.dumps([os.getpid(), nested.pid]))\n"
            "    delay, code =",
        )
        fixture.write_text(text)
        self.controls(keeper=[90, 0])
        self.door("go", 0)
        path = self.home / "state" / JOB / "job.json"
        wrapper = json.loads(path.read_text())["runs"][-1]["programs"]["keeper"]
        pids = [wrapper["pid"], *json.loads((self.home / "pids").read_text())]
        targets = {pid: identity(pid) for pid in pids}
        try:
            self.assertEqual(targets[wrapper["pid"]], wrapper["identity"])
            self.assertIsNotNone(targets[pids[-1]])
            os.kill(wrapper["pid"], signal.SIGSTOP)
            with patch.object(popcorn_door, "STOP_GRACE", 0.25):
                self.assertEqual(self.timed_door("stop"), (f"STOPPED {JOB}", []))
            self.assertFalse([pid for pid in pids if identity(pid) is not None],
                             "stopped job still has a live fixture process")
        finally:
            for pid, expected in reversed(list(targets.items())):
                if expected is not None and identity(pid) == expected:
                    os.kill(pid, signal.SIGKILL)

    def test_result_verdicts_and_process_exits(self):
        self.ready()
        self.queue.write_text(f"{JOB}\nnext-job\n")
        self.assertNotIn("NEXT ", self.door("result", 0))
        self.controls(person=[None, 3], line_guard=[None, 3], keeper=[None, 7])
        self.door("go", 0)
        self.release("person", "line_guard", "keeper")
        out = self.door("result", 0)
        for word in ("waiting", "ASSEMBLY", "PERSON", "ALARM", "DIED"):
            self.assertIn(word, out)
        self.assertNotIn("NEXT ", out)
        self.assertIn(out.splitlines()[-1], self.door("status", 0, job=None))
        target = self.clone / f"factory/verdicts/{TASK}.json"
        target.parent.mkdir()
        for verdict in ("REFUSED", "PARKED"):
            target.write_text(json.dumps(dict(verdict=verdict, commit=self.tip())))
            self.push(verdict)
            out = self.door("result", 0)
            self.assertIn(f"{TASK} {verdict}", out)
            self.assertNotIn("NEXT ", out)

    def test_queue_on_done_and_unscoped_status(self):
        self.ready()
        self.pass_gate()
        self.door("review", 0)
        self.finish_review()
        done = self.door("result", 0).splitlines()
        self.assertEqual(done[-1], "DONE")
        self.assertFalse(any(line.startswith(("NEXT ", "QUEUE ")) for line in done))
        status = self.door("status", 0, job=None).splitlines()
        self.assertFalse(any(line.startswith(("Queue ", "QUEUE ")) for line in status))
        scoped = self.door("status", 0)
        calls = self.calls()
        contents = f"\n{JOB}\n  \nnext-job\n\nlast-job\n".encode()
        self.queue.write_bytes(contents)

        result = self.door("result", 0).splitlines()
        self.assertEqual(result, [*done[:-1], "NEXT next-job", "DONE"])
        self.assertEqual(self.door("status", 0, job=None).splitlines(),
                         [*status, f"Queue {JOB}, next-job, last-job"])
        self.assertEqual(self.door("status", 0), scoped)
        state = self.home / "state"
        self.assertEqual(json.loads((state / JOB / "job.json").read_text())["last"],
                         "DONE")
        self.assertFalse((state / "next-job").exists())
        self.assertEqual(self.calls(), calls)
        self.assertEqual(self.queue.read_bytes(), contents)

        for contents, queue_line in (
            (b"\n \n", []),
            (b"next-job\n", ["Queue next-job"]),
            (f"next-job\n{JOB}".encode(), [f"Queue next-job, {JOB}"]),
        ):
            with self.subTest(contents=contents):
                self.queue.write_bytes(contents)
                self.assertEqual(self.door("result", 0).splitlines(), done)
                self.assertEqual(self.door("status", 0, job=None).splitlines(),
                                 status + queue_line)

    def test_queue_faults_preserve_done_and_are_shared_with_status(self):
        self.ready()
        self.pass_gate()
        self.door("review", 0)
        self.finish_review()
        done = self.door("result", 0).splitlines()
        self.assertEqual(done[-1], "DONE")
        status = self.door("status", 0, job=None).splitlines()
        for contents, reason in (
            (f"{JOB}\nnext-job\n".encode() + b"\xff\n", "invalid UTF-8"),
            (f"{JOB}\nnext-job\n{JOB}\n".encode(), "duplicate job"),
            (f"{JOB}\nnext-job\nUPPER-case\n".encode(), "invalid job name"),
            (None, "symlink"),
        ):
            with self.subTest(reason=reason):
                self.queue.unlink(missing_ok=True)
                if contents is None:
                    target = self.plan.parent / "queue-target"
                    target.write_text(f"{JOB}\nnext-job\n")
                    self.queue.symlink_to(target)
                else:
                    self.queue.write_bytes(contents)
                fault = f"QUEUE fault: {reason}"
                self.assertEqual(self.door("result", 0).splitlines(),
                                 [*done[:-1], fault, "DONE"])
                self.assertEqual(self.door("status", 0, job=None).splitlines(),
                                 [*status, fault])
                self.assertNotIn("QUEUE fault:", self.door("status", 0))

    def test_real_gate_review_and_done(self):
        self.ready()
        self.door("review", 2)
        self.pass_gate()
        out = self.door("result", 0)
        self.assertIn(f"{TASK} PASSED", out)
        self.assertIn("ASSEMBLY PASSED current", out)
        self.assertNotIn("DONE", out)
        self.door("review", 0)
        time.sleep(0.4)
        self.assertTrue(self.door("result", 0).endswith("DONE"))
        call = next(c for c in self.calls() if c[0] == "grokctl")
        self.assertNotEqual(call[-1], str(self.clone))
        self.assertIn("review", call[1])
        for word in ("correctness", "safety", "plan-match", "SPEC.md"):
            self.assertIn(word, " ".join(call[1]))

    def test_video_from_publish_to_done_and_retries_after_file_changes(self):
        self.video_plan()
        self.assertRegex(self.door("video", 1), "^VIDEO failed: ")
        self.ready()
        self.assertRegex(self.door("video", 1), "^VIDEO failed: ")
        self.controls(keeper=[None, 0], line_guard=[None, 0], person=[None, 0])
        self.door("go", 0)
        site = self.clone / BUILD / "site"
        site.mkdir()
        (site / "index.html").write_text("original page")
        self.pass_gate()
        self.assertRegex(self.door("video", 1), "^VIDEO failed: ")
        self.queue.write_text(f"{JOB}\nnext-job\n")
        self.door("review", 0)
        self.finish_review()
        self.assertIn("VIDEO missing", self.door("result", 0).splitlines())
        self.assertEqual(self.door("wait", 0), "NEEDS VIDEO: run video")
        directory = self.home / "state" / JOB
        state = directory / "job.json"
        commit, = json.loads(state.read_text())["reviews"]
        video = directory / f"video-{commit[:12]}.mp4"
        for mode in ("fail", "missing", "bad json"):
            self.controls(video=mode)
            self.assertEqual(self.door("video", 1), "VIDEO failed: last video diagnostic")
            self.assertNotIn("video", json.loads(state.read_text()))
            self.assertFalse(video.exists())
        self.controls()
        self.assertEqual(self.door("video", 0), f"VIDEO saved {video}")
        self.assertEqual(video.read_bytes(), b"fake video")
        self.assertEqual(self.door("result", 0).splitlines()[-3:],
                         [f"VIDEO saved {video}", "NEXT next-job", "DONE"])
        self.assertEqual(self.door("wait", 0), "DONE: run result")
        calls = self.home / "video-calls"
        log = calls.read_text()
        page, clicks, job, head, text = json.loads(log.splitlines()[-1])
        self.assertTrue(page.endswith(f"/{BUILD}/site"))
        self.assertFalse(Path(page).exists())
        self.assertFalse(Path(clicks).exists())
        self.assertEqual((job, head, text), (JOB, commit, "original page"))
        self.assertEqual(json.loads(state.read_text())["video"],
                         {"commit": commit, "path": str(video), "size": video.stat().st_size})
        self.assertEqual(self.door("video", 0), f"VIDEO already there {video}")
        self.assertEqual(calls.read_text(), log)
        for remove in (False, True):
            if remove:
                video.unlink()
            else:
                video.write_bytes(b"truncated")
            self.assertIn("VIDEO missing", self.door("result", 0).splitlines())
            self.assertEqual(self.door("wait", 0), "NEEDS VIDEO: run video")
            self.assertEqual(self.door("video", 0), f"VIDEO saved {video}")
        data = json.loads(state.read_text())
        data["video"]["commit"] = "0" * 40
        state.write_text(json.dumps(data))
        self.assertIn("VIDEO missing", self.door("result", 0).splitlines())
        self.assertEqual(self.door("video", 0), f"VIDEO saved {video}")

    def test_video_refuses_stale_assembly_and_times_out_with_last_line(self):
        self.publish_page()
        self.door("review", 0)
        self.finish_review()
        original_run = popcorn_door.run
        attempts = []

        def timeout(args, **options):
            if args[0] == self.config["video"]:
                attempts.append(options["timeout"])
                raise subprocess.TimeoutExpired(args, options["timeout"], stderr=b"working\ntimed out\n")
            return original_run(args, **options)

        with patch.object(popcorn_door, "run", side_effect=timeout):
            self.assertEqual(self.timed_door("video", code=1)[0], "VIDEO failed: timed out")
        self.assertEqual(attempts, [180])
        state = self.home / "state" / JOB
        self.assertNotIn("video", json.loads((state / "job.json").read_text()))
        self.assertEqual(list(state.glob("*.mp4")), [])
        path = self.clone / "factory/verdicts/_assembly.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | {"inputs": {}}))
        self.push("stale assembly")
        self.assertRegex(self.door("video", 1), "^VIDEO failed: ")
        self.assertFalse((self.home / "video-calls").exists())

    def test_repair_video_uses_base_recipe_and_its_own_reviewed_page(self):
        (self.plan / "tests/test_check.py").write_text(
            f"from pathlib import Path\nassert Path('{BUILD}/greet.txt').read_text().startswith('hello')\n")
        self.publish_page()
        self.controls(review="VERDICT: FIX FIRST")
        self.door("review", 0)
        self.finish_review()
        self.assertRegex(self.door("video", 1), "^VIDEO failed: ")
        job, task = "hello-world-fix", "repair-page"
        tasks, row = self.repair_plan(job, task, "hello, repaired", [TASK])
        tasks.write_text(json.dumps([row | {"files": [f"{BUILD}/video.json"]}]))
        self.assertIn("files entry is outside the build or names plan tests/spec", self.door("check", 2, job=job))
        tasks.write_text(json.dumps([row | {"files": [f"{BUILD}/greet.txt", f"{BUILD}/site/"]}]))
        self.config_file.write_text(json.dumps({key: value for key, value in self.config.items() if key != "video"}))
        self.assertIn("video.json:", self.door("check", 2, job=job))
        self.config_file.write_text(json.dumps(self.config))
        self.door("publish", 0, job=job)
        (self.clone / BUILD / "site/index.html").write_text("repaired page")
        self.pass_gate(task, "hello, repaired")
        self.controls()
        self.door("review", 0, job=job)
        self.finish_review(job)
        self.assertIn("VIDEO missing", self.door("result", 0, job=job).splitlines())
        self.assertFalse(self.door("result", 0).endswith(f"REPAIRED by {job}"))
        directory = self.home / "state" / job
        commit, = json.loads((directory / "job.json").read_text())["reviews"]
        saved = directory / f"video-{commit[:12]}.mp4"
        self.assertEqual(self.door("video", 0, job=job), f"VIDEO saved {saved}")
        page, _, name, head, text = json.loads((self.home / "video-calls").read_text())
        self.assertTrue(page.endswith(f"/{BUILD}/site"))
        self.assertEqual((name, head, text), (job, commit, "repaired page"))
        self.assertTrue(self.door("result", 0, job=job).endswith("DONE"))
        self.assertTrue(self.door("result", 0).endswith(f"REPAIRED by {job}"))
        saved.unlink()
        self.assertFalse(self.door("result", 0).endswith(f"REPAIRED by {job}"))

    def test_review_rejects_quoted_verdict_and_stale_assembly(self):
        self.ready()
        self.pass_gate()
        self.controls(review='Echo of prompt:\n```\nVERDICT: PASS\n```')
        self.door("review", 0)
        time.sleep(0.4)
        self.assertNotIn("DONE", self.door("result", 0))
        path = self.clone / "factory/verdicts/_assembly.json"
        assembly = json.loads(path.read_text())
        assembly["inputs"] = {}
        path.write_text(json.dumps(assembly))
        self.push("stale assembly")
        self.assertIn("ASSEMBLY PASSED stale", self.door("result", 0))
        self.door("review", 2)

    def test_lock_blocks_second_call(self):
        state = self.home / "state"
        state.mkdir()
        with (state / ".lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("busy", self.door("status", 2, job=None))
        self.door("status", 0, job=None)

    def test_stop_checks_pid_start_time_and_command_line(self):
        self.ready()
        self.door("go", 0)
        path = self.home / "state" / JOB / "job.json"
        original = path.read_text()
        try:
            data = json.loads(original)
            programs = data["runs"][-1]["programs"]
            programs["keeper"]["identity"][0][0] += 1
            programs["person"]["identity"][1][-1] = "wrong-command"
            path.write_text(json.dumps(data))
            self.door("stop", 0)
        finally:
            path.write_text(original)
        out = self.door("status", 0)
        self.assertIn("keeper alive", out)
        self.assertIn("person alive", out)
        self.door("stop", 0)
        self.assertNotIn(" alive", self.door("status", 0))

    def test_other_job_cannot_go(self):
        self.ready()
        self.door("go", 0)
        job = "other-world"
        build = f"factory/builds/{job}"
        plan = self.plan.parent / job
        (plan / "tests").mkdir(parents=True)
        (plan / "SPEC.md").write_text("Write the second greeting.\n")
        (plan / "tests/test_other.py").write_text(
            f"from pathlib import Path\nassert Path('{build}/other').is_file()\n")
        row = self.row | {"id": "other-task", "files": [f"{build}/other"], "spec": f"{build}/SPEC.md",
                          "done": f"python3 -B {build}/tests/test_other.py"}
        (plan / "tasks.json").write_text(json.dumps([row]))
        for verb in ("publish", "ask", "answer"):
            self.door(verb, 0, job=job)
        self.assertIn("already running", self.door("go", 2, job=job))

    def test_alarm_prevents_done_with_a_review_pass(self):
        self.ready()
        self.queue.write_text(f"{JOB}\nnext-job\n")
        self.controls(line_guard=[None, 3])
        self.door("go", 0)
        self.pass_gate()
        self.door("review", 0)
        self.release("line_guard")
        time.sleep(0.4)
        out = self.door("result", 0)
        self.assertIn("ALARM", out)
        self.assertIn("REVIEW PASS", out)
        self.assertNotIn("DONE", out)
        self.assertNotIn("NEXT ", out)

    def test_review_fix_verdict_and_commit_binding(self):
        self.ready()
        self.queue.write_text(f"{JOB}\nnext-job\n")
        self.pass_gate()
        self.controls(review="Some problems.\nVERDICT: FIX FIRST")
        self.door("review", 0)
        time.sleep(0.4)
        self.assertIn("REVIEW FIX FIRST", self.door("review", 0))
        out = self.door("result", 0)
        self.assertIn("REVIEW FIX FIRST", out)
        self.assertNotIn("DONE", out)
        self.assertNotIn("NEXT ", out)
        assembly = self.clone / "factory/verdicts/_assembly.json"
        verdict = json.loads(assembly.read_text())
        verdict["commit"] = self.tip()
        assembly.write_text(json.dumps(verdict))
        self.push("next assembly record")
        self.assertNotIn("REVIEW FIX FIRST", self.door("result", 0))
        self.assertIn("does not match", self.door("review", 2))

    def test_ask_remembers_press_time_and_refuses_old_reply(self):
        self.door("publish", 0)
        before = time.time()
        self.door("ask", 0)
        self.controls(reply={"text": "KEEPER old", "ts": str(before)})
        self.assertIn("No reply", self.door("answer", 0))
        epoch = float(self.calls()[-1][1][4])
        self.assertGreater(epoch, before)
        self.door("go", 2)

    def test_removed_id_cannot_be_reused(self):
        task_file = self.clone / "factory/tasks.json"
        task_file.write_text(json.dumps({"tasks": [self.row]}))
        self.push("previous use")
        task_file.write_text('{"tasks": []}\n')
        self.push("remove previous use")
        self.assertIn("used before", self.door("check", 2))

    def test_main_branch_and_unrelated_pid_are_preserved(self):
        self.config_file.write_text(json.dumps(self.config | {"line": "main"}))
        self.door("publish", 2)
        self.config_file.write_text(json.dumps(self.config))
        self.ready()
        self.door("go", 0)
        path = self.home / "state" / JOB / "job.json"
        original = path.read_text()
        data = json.loads(original)
        data["runs"][-1]["programs"]["person"]["pid"] = os.getpid()
        try:
            path.write_text(json.dumps(data))
            self.door("stop", 0)
        finally:
            path.write_text(original)

    def test_successive_done_checks_get_fresh_copies(self):
        (self.plan / "tests/test_write.py").write_text(
            "from pathlib import Path\nPath('scratch').touch()\nraise SystemExit(1)\n")
        (self.plan / "tests/test_read.py").write_text(
            "from pathlib import Path\nassert Path('scratch').exists()\n")
        self.rows(self.row | {"done": f"python3 -B {BUILD}/tests/test_write.py"},
                  self.row | {"id": "later", "files": [f"{BUILD}/later"],
                              "done": f"python3 -B {BUILD}/tests/test_read.py"})
        self.assertTrue(self.door("check", 0).endswith("PLAN OK"))
        self.assertFalse((self.clone / "scratch").exists())

    def test_review_reports_bad_receipt_then_can_retry(self):
        self.ready()
        self.pass_gate()
        self.controls(review="VERDICT: PASS", review_exit=4)
        self.door("review", 0)
        time.sleep(0.4)
        self.assertIn("REVIEW no verdict", self.door("review", 0))
        self.assertNotIn("DONE", self.door("result", 0))
        self.controls()
        self.door("review", 0)
        time.sleep(0.4)
        self.assertTrue(self.door("result", 0).endswith("DONE"))

    def test_plan_parent_symlink_refused(self):
        real_plans = self.home / "elsewhere"
        self.plan.parent.rename(real_plans)
        self.plan.parent.symlink_to(real_plans)
        self.assertIn("symlink", self.door("check", 2))

    def test_check_reports_prepass_alongside_row_faults(self):
        self.rows(self.row | {"done": "true", "spec": "wrong"})
        out = self.door("check", 2)
        self.assertIn("wrong spec", out)
        self.assertIn("already passes", out)

    def set_budget(self, **changes):
        self.config["budget"] = dict(minutes=1440, refusals=0, reminders=0) | changes
        self.config_file.write_text(json.dumps(self.config))

    def budget_log(self, run=1, *, job=JOB):
        path = self.home / "state" / job / f"{run}-keeper-state/keeper-log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def keeper_record(self, run=1, *, job=JOB, at=None, **fields):
        with patch.object(sys, "path", [str(REF), *sys.path]):
            import keeper

        log = self.budget_log(run, job=job)
        with redirect_stdout(StringIO()):
            keeper._log(log.parent, dict(
                at=at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                passed=92, tasks=92, refused=0, gate_late=[], needs_a_person=[],
                quiet=True,
            ) | fields)

    def progress_file(self, number=1, *, job=JOB):
        return self.home / "state" / job / f"{number}-progress.jsonl"

    def progress(self, number=1):
        raw = self.progress_file(number).read_bytes()
        self.assertTrue(raw.endswith(b"\n"))
        rows = [json.loads(line) for line in raw.splitlines()]
        for row in rows:
            self.assertEqual(set(row), {"at", "passed", "tasks", "refused"})
            at = datetime.fromisoformat(row.pop("at"))
            self.assertIsNotNone(at.utcoffset())
            self.assertEqual(at.microsecond, 0)
        return rows

    def legacy_run(self, path):
        data = json.loads(path.read_text())
        data["runs"][0].pop("progress", None)
        path.write_text(json.dumps(data))
        self.progress_file().unlink(missing_ok=True)

    def test_go_progress_and_wait_observe_own_verdicts_only(self):
        ids = ["extra-one", "extra-two", "extra-three"]
        self.rows(self.row, *(self.row | {"id": task, "files": [f"{BUILD}/{task}"]}
                              for task in ids))
        self.resume_fixture()
        initial = dict(passed=0, tasks=4, refused=0)
        self.assertEqual(self.progress(), [initial])
        self.keeper_record()  # A whole-line keeper pass says 92 of 92.
        self.set_budget(refusals=10)
        before = self.progress_file().read_bytes()
        self.door("status", 0)
        self.door("result", 0)
        self.assertEqual(self.progress_file().read_bytes(), before)

        def verdict(task, word, **fields):
            folder = self.clone / "factory/verdicts"
            folder.mkdir(exist_ok=True)
            (folder / f"{task}.json").write_text(json.dumps(dict(
                task=task, verdict=word, branch=f"dot/{task}", commit=self.tip(),
                faults=[], check_ran_without_network=False,
                judged_at="2026-01-01T00:00:00+00:00",
            ) | fields))

        def change(poll):
            if poll == 1:
                verdict("unrelated-task", "REFUSED")
            elif poll == 2:
                verdict(TASK, "REFUSED", faults=["check failed"])
                verdict(ids[0], "PASSED", refused_after_pass=[self.tip()])
            elif poll == 3:
                verdict(TASK, "PASSED")
            else:
                return
            self.push(f"gate verdict change {poll}")

        self.assertEqual(self.timed_door("wait", "--minutes", "4", on_sleep=change)[0],
                         "Still waiting")
        tip = self.tip()
        verdict(ids[1], "PARKED", refused_commits=[tip, "a" * 40])
        self.push("gate parks task")
        self.assertEqual(self.door("wait", 0), f"{ids[1]} PARKED: run result")
        self.assertEqual(self.progress(), [initial, dict(passed=1, tasks=4, refused=2),
                                          dict(passed=2, tasks=4, refused=1),
                                          dict(passed=2, tasks=4, refused=3)])

    def test_wait_progress_write_failure_preserves_answer_and_lines(self):
        self.resume_fixture()
        self.pass_gate()
        before = self.progress_file().read_bytes()
        original = popcorn_door.atomic

        def fail_progress(path, value):
            if path == self.progress_file():
                raise OSError("test disk write failed")
            return original(path, value)

        with patch.object(popcorn_door, "atomic", side_effect=fail_progress) as write:
            self.assertEqual(self.timed_door("wait")[0], "NEEDS REVIEW: run result")
        self.assertTrue(any(call.args[0] == self.progress_file() for call in write.call_args_list))
        self.assertEqual(self.progress_file().read_bytes(), before)
        with (self.home / "state/.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.timed_door("wait")[0], "NEEDS REVIEW: run result")
            self.assertEqual(self.progress_file().read_bytes(), before)
        self.assertEqual(self.door("wait", 0), "NEEDS REVIEW: run result")
        self.assertEqual(self.progress(), [dict(passed=0, tasks=1, refused=0),
                                          dict(passed=1, tasks=1, refused=0)])

    def test_wait_counts_observed_refusal_when_stop_skips_progress_write(self):
        self.resume_fixture()
        self.set_budget()
        self.judge_task(TASK, "greet.txt", "wrong greeting", "REFUSED")
        before = self.progress_file().read_bytes()
        progress_at = popcorn_door.Door.progress_at
        run = popcorn_door.run
        budget_results = []

        def observe_then_stop(door, record, tip):
            observed = progress_at(door, record, tip)
            self.door("stop", 0)
            return observed

        def inspect(args, **options):
            result = run(args, **options)
            if Path(args[2]).name == "job_budget.py":
                budget_results.append(json.loads(result.stdout)["used"]["refusals"])
            return result

        with (patch.object(popcorn_door.Door, "progress_at", observe_then_stop),
              patch.object(popcorn_door, "run", side_effect=inspect)):
            self.assertEqual(self.timed_door("wait")[0], f"STOPPED {JOB}")
        self.assertEqual(self.progress_file().read_bytes(), before)
        self.assertEqual(budget_results, [1])

    def test_wait_reaches_done_after_restart_without_first_keeper_log(self):
        path = self.resume_fixture(hold_review=True)
        old_log = self.budget_log()
        self.assertEqual(old_log.read_bytes(), b"")
        self.crash_workers(list(json.loads(path.read_text())["runs"][0]["programs"].values()))
        old_log.unlink()
        self.set_budget()
        resumed = self.door("resume", 0, job=None)
        self.assertEqual(resumed, f"RESUMED {JOB}")
        self.assertFalse(old_log.exists())
        self.assertEqual(sum((row[2] or "").startswith("GO ") for row in self.calls()), 1)
        self.pass_gate()
        self.door("review", 0)

        output, sleeps = self.timed_door(
            "wait", "--minutes", "2", on_sleep=lambda _: self.finish_review(release=True))
        self.assertEqual(sleeps, [60])
        self.assertEqual(output, "BUDGET cannot be read: Invalid budget, log, or time.\n"
                                 "DONE: run result")
        self.assertEqual(self.door("wait", 0), output)
        result = self.door("result", 0).splitlines()[-1]
        self.assertEqual(result, "DONE")
        print(f"{resumed}\n{output}\n{result}", flush=True)

    def test_interrupted_run_minutes_use_last_progress_or_keeper_touch(self):
        path = self.resume_fixture()
        now = int(time.time())
        row = json.loads(self.progress_file().read_text())
        self.progress_file().write_text("".join(
            json.dumps(row | {"at": datetime.fromtimestamp(now + offset, timezone.utc)
                               .isoformat()}) + "\n"
            for offset in (-600, -460)))
        lock = self.budget_log().with_name("keeper.lock")
        self.assertFalse(lock.exists())
        self.release(*popcorn_door.WORKERS)
        self.set_budget(minutes=3)
        self.assertTrue(self.door("wait", 0).startswith("DIED keeper exit 0"))
        for name in popcorn_door.WORKERS:
            (self.home / f"release-{name}").unlink()
        self.assertEqual(self.door("resume", 0, job=None), f"RESUMED {JOB}")
        self.set_budget(minutes=1)
        self.assertEqual(self.door("go", 2),
                         "BUDGET spent: Minutes used is 2, more than the limit of 1.")
        for offset, used in ((-520, 2), (-340, 4)):
            lock.touch()
            os.utime(lock, (now + offset, now + offset))
            self.assertEqual(self.door("go", 2),
                             f"BUDGET spent: Minutes used is {used}, more than the limit of 1.")
        data = json.loads(path.read_text())
        data["runs"][0]["stopped_at"] = now - 400
        path.write_text(json.dumps(data))
        self.assertEqual(self.door("go", 2),
                         "BUDGET spent: Minutes used is 3, more than the limit of 1.")

    def test_resume_progress_budget_excludes_gap_and_reads_reminders_in_order(self):
        path = self.resume_fixture()
        saved = self.progress_file().read_bytes()
        self.release(*popcorn_door.WORKERS)
        for name in popcorn_door.WORKERS:
            (self.home / f"release-{name}").unlink()
        self.assertEqual(self.door("resume", 0, job=None), f"RESUMED {JOB}")
        self.assertEqual(self.progress_file().read_bytes(), saved)
        self.assertEqual(self.progress(2), [dict(passed=0, tasks=1, refused=0)])
        self.assertEqual(len(json.loads(path.read_text())["runs"]), 2)

        now = int(time.time())

        def stamp(offset):
            return datetime.fromtimestamp(now + offset, timezone.utc).isoformat()

        for number, offsets in ((1, (-3600, -3520)), (2, (-80,))):
            self.progress_file(number).write_text("".join(
                json.dumps(dict(at=stamp(offset), passed=0, tasks=1, refused=1)) + "\n"
                for offset in offsets))
        self.keeper_record(at=stamp(-3610))
        self.keeper_record(at=stamp(-3550), passed=80, refused=12,
                           rule="REFUSED_IDLE", quiet=False)
        self.keeper_record(2, at=stamp(-70), passed=85, refused=7,
                           rule="REFUSED_IDLE", arrival="ARRIVED")
        self.set_budget(minutes=1, refusals=1, reminders=1)
        original = popcorn_door.run

        def inspect(args, **options):
            if Path(args[2]).name == "job_budget.py":
                rows = [json.loads(line) for line in Path(args[4]).read_text().splitlines()]
                self.assertEqual([row["at"] for row in rows],
                                 list(map(stamp, (-3600, -3550, -3520, -80, -70, 0))))
                self.assertEqual([row.get("refused") for row in rows], [1, None, 1, 1, None, 0])
            return original(args, **options)

        with (patch.object(popcorn_door, "run", side_effect=inspect),
              patch.object(popcorn_door, "datetime", wraps=datetime) as date):
            date.now.return_value = datetime.fromtimestamp(now, timezone.utc)
            out, _ = self.timed_door("wait", "--minutes", "1")
        self.assertEqual(out, "BUDGET spent: Minutes used is 2, more than the limit of 1. "
                              "Reminders used is 2, more than the limit of 1.")

    def test_silent_run_starts_budget_even_without_keeper_records(self):
        self.resume_fixture()
        self.budget_log().unlink(missing_ok=True)
        row = json.loads(self.progress_file().read_text())
        row["at"] = datetime.fromtimestamp(time.time() - 130, timezone.utc).isoformat(
            timespec="seconds")
        self.progress_file().write_text(json.dumps(row) + "\n")
        self.set_budget(minutes=1)
        self.assertEqual(self.door("wait", 0),
                         "BUDGET spent: Minutes used is 2, more than the limit of 1.")

    def test_paused_minutes_survive_a_quiet_run_and_a_long_stop(self):
        path = self.resume_fixture()
        row = json.loads(self.progress_file().read_text())
        row["at"] = datetime.fromtimestamp(time.time() - 130, timezone.utc).isoformat(
            timespec="seconds")
        self.progress_file().write_text(json.dumps(row) + "\n")
        self.set_budget(minutes=1)
        spent = "BUDGET spent: Minutes used is 2, more than the limit of 1."
        self.assertEqual(self.door("wait", 0), spent)
        data = json.loads(path.read_text())
        stop = data["runs"][0]["stopped_at"]
        data["runs"][0]["stopped_at"] = stop - 3600
        path.write_text(json.dumps(data))
        at = datetime.fromisoformat(row["at"]).timestamp() - 3600
        row["at"] = datetime.fromtimestamp(at, timezone.utc).isoformat()
        self.progress_file().write_text(json.dumps(row) + "\n")
        self.assertEqual(self.door("go", 2), spent)
        self.set_budget(minutes=2)
        self.assertEqual(self.door("go", 0), f"RESUMED {JOB}")
        self.assertEqual(self.timed_door("wait", "--minutes", "1")[0], "Still waiting")

    def test_legacy_pause_preserves_spent_minutes_until_budget_raised(self):
        self.legacy_run(self.resume_fixture())
        at = datetime.fromtimestamp(time.time() - 130, timezone.utc).isoformat(
            timespec="seconds")
        self.keeper_record(at=at)
        self.set_budget(minutes=1)
        spent = "BUDGET spent: Minutes used is 2, more than the limit of 1."
        self.assertEqual(self.door("wait", 0), spent)
        self.assertEqual(self.door("go", 2), spent)

    def test_missing_or_damaged_progress_cannot_pass_budget_unseen(self):
        self.resume_fixture()
        self.set_budget()
        path = self.progress_file()
        saved = path.read_bytes()
        for contents in (saved + b'{"cut\n', b'{"cut', b"", None):
            with self.subTest(contents=contents):
                if contents is None:
                    path.unlink()
                else:
                    path.write_bytes(contents)
                self.assertEqual(self.timed_door("wait", "--minutes", "1")[0],
                                 "BUDGET cannot be read: Invalid budget, log, or time.\n"
                                 "Still waiting")
        self.assertEqual(self.door("status", 0).count(" alive"), 3)

    def test_budget_pauses_across_runs_and_go_keeps_first_send(self):
        path = self.resume_fixture()
        self.legacy_run(path)
        self.keeper_record(passed=91, refused=1, quiet=False, gate_late=["other-task"])
        log = self.budget_log()
        log.write_bytes(log.read_bytes() + b'{"cut')
        self.release(*popcorn_door.WORKERS)
        self.controls(**{name: [None, 0] for name in popcorn_door.WORKERS})
        for name in popcorn_door.WORKERS:
            (self.home / f"release-{name}").unlink()
        self.assertEqual(self.door("resume", 0, job=None), f"RESUMED {JOB}")
        self.keeper_record(2, rule="REFUSED_IDLE", quiet=False, passed=91, refused=1)
        log = self.budget_log(2)
        log.write_bytes(log.read_bytes().rstrip(b"\n"))
        self.set_budget()
        spent = ("BUDGET spent: Refusals used is 1, more than the limit of 0. "
                 "Reminders used is 1, more than the limit of 0.")
        self.assertEqual(self.door("wait", 0), spent)
        stopped = json.loads(path.read_text())["runs"]
        self.assertTrue(all(slot["stopped"] for slot in stopped))
        status = self.door("status", 0)
        self.assertIn(f"{JOB} paused: budget", status)
        self.assertNotIn(" alive", status)
        self.assertEqual(self.door("go", 2), spent)
        self.set_budget(refusals=1, reminders=1)
        self.assertEqual(self.door("resume", 0, job=None), "Nothing to resume")
        self.assertEqual(json.loads(path.read_text())["runs"], stopped)
        self.door("go", 0)
        restarted = json.loads(path.read_text())["runs"]
        self.assertEqual([slot["go"] for slot in restarted], ["sent"] * 3)
        self.assertNotIn("paused: budget", self.door("status", 0))
        self.assertEqual(sum((row[2] or "").startswith("GO ") for row in self.calls()), 1)

    def test_budget_is_checked_on_a_later_wait_poll(self):
        self.resume_fixture()
        self.set_budget()
        out, sleeps = self.timed_door(
            "wait", on_sleep=lambda _: self.keeper_record(rule="REFUSED_IDLE", quiet=False,
                                                          passed=91, refused=1))
        self.assertTrue(sleeps)
        self.assertEqual(out, "BUDGET spent: Reminders used is 1, more than the limit of 0.")

    def test_wait_retries_unreadable_budget_and_clears_warning_on_recovery(self):
        self.resume_fixture()
        self.set_budget()
        log = self.budget_log()
        log.write_text("bad complete line\n")

        def replace_log(poll):
            if poll == 1:
                log.write_text("")
                self.keeper_record(rule="REFUSED_IDLE", quiet=False)

        out, _ = self.timed_door("wait", on_sleep=replace_log)
        self.assertEqual(out, "BUDGET spent: Reminders used is 1, more than the limit of 0.")

    def test_spent_budget_waits_for_busy_door_then_pauses(self):
        self.resume_fixture()
        self.pass_gate()
        self.set_budget()
        self.keeper_record(rule="REFUSED_IDLE", quiet=False, passed=91, refused=1)
        with (self.home / "state/.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            out, _ = self.timed_door(
                "wait", "--minutes", "1", on_sleep=lambda _: fcntl.flock(lock, fcntl.LOCK_UN))
        self.assertEqual(out, "BUDGET spent: Reminders used is 1, more than the limit of 0.")
        status = self.door("status", 0)
        self.assertIn(f"{JOB} paused: budget", status)
        self.assertNotIn(" alive", status)

    def test_spent_budget_times_out_if_door_stays_busy(self):
        path = self.resume_fixture()
        before = path.read_bytes()
        self.set_budget()
        self.keeper_record(rule="REFUSED_IDLE", quiet=False, passed=91, refused=1)
        with (self.home / "state/.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            out, sleeps = self.timed_door("wait", "--minutes", "1", code=1)
        self.assertEqual(
            out, "BUDGET spent: Reminders used is 1, more than the limit of 0.; not paused yet")
        self.assertEqual(sum(sleeps), 60)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.door("status", 0).count(" alive"), 3)

    def test_spent_budget_yields_to_review_pass_while_door_is_busy(self):
        path = self.resume_fixture(hold_review=True)
        self.pass_gate()
        self.door("review", 0)
        before = path.read_bytes()
        self.set_budget()
        self.keeper_record(rule="REFUSED_IDLE", quiet=False, passed=91, refused=1)
        with (self.home / "state/.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)

            def pass_review(_):
                self.finish_review(release=True)
                fcntl.flock(lock, fcntl.LOCK_UN)

            out, _ = self.timed_door("wait", "--minutes", "1", on_sleep=pass_review)
        self.assertEqual(out, "DONE: run result")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.door("status", 0).count(" alive"), 3)

    def test_budget_requires_older_logs_but_allows_missing_newest_log(self):
        path = self.resume_fixture()
        old_log = self.budget_log()
        old_log.touch()
        self.release(*popcorn_door.WORKERS)
        self.controls(**{name: [None, 0] for name in popcorn_door.WORKERS})
        for name in popcorn_door.WORKERS:
            (self.home / f"release-{name}").unlink()
        self.assertEqual(self.door("resume", 0, job=None), f"RESUMED {JOB}")
        self.set_budget()
        self.assertEqual(self.timed_door("wait", "--minutes", "1")[0], "Still waiting")
        before = path.read_bytes()
        old_log.unlink()
        self.keeper_record(2, rule="REFUSED_IDLE", quiet=False, passed=91, refused=1)
        expected = "BUDGET cannot be read: Invalid budget, log, or time."
        self.assertEqual(self.timed_door("wait", "--minutes", "1")[0],
                         expected + "\nStill waiting")
        self.assertEqual(self.door("go", 1), expected)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.door("status", 0).count(" alive"), 3)

    def test_bad_budget_or_log_and_timeout_leave_programs_alive(self):
        path = self.resume_fixture()
        before = path.read_bytes()
        expected = "BUDGET cannot be read: Invalid budget, log, or time."
        for budget in ({"extra": 1}, {"minutes": True},
                       {"minutes": 1441}, {"reminders": -1}):
            self.set_budget(**budget)
            self.assertEqual(self.timed_door("wait", "--minutes", "1")[0],
                             expected + "\nStill waiting")
        self.config["budget"] = {"minutes": 10, "refusals": 1}
        self.config_file.write_text(json.dumps(self.config))
        self.assertEqual(self.timed_door("wait", "--minutes", "1")[0],
                         expected + "\nStill waiting")
        self.set_budget()
        log = self.budget_log()
        log.write_text("bad complete line\n")
        self.assertEqual(self.timed_door("wait", "--minutes", "1")[0],
                         expected + "\nStill waiting")
        log.write_text("")
        original = popcorn_door.run

        def timeout(args, **options):
            if Path(args[2]).name == "job_budget.py":
                self.assertEqual(options["timeout"], 10)
                raise subprocess.TimeoutExpired(args, 10, stderr=b"last budget diagnostic\n")
            return original(args, **options)

        with patch.object(popcorn_door, "run", side_effect=timeout):
            out, _ = self.timed_door("wait", "--minutes", "1")
        self.assertEqual(out, "BUDGET cannot be read: last budget diagnostic\nStill waiting")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.door("status", 0).count(" alive"), 3)

    def test_repair_budget_counts_only_its_own_logs(self):
        self.blocked_plan()
        self.controls(**{name: [None, 0] for name in popcorn_door.WORKERS})
        self.door("go", 0)
        self.pass_gate()
        self.door("stop", 0)
        repair = JOB + "-fix"
        self.repair_plan(repair, "repair-budget", "hello!", [TASK])
        for _ in range(2):
            self.keeper_record(rule="REFUSED_IDLE", quiet=False, passed=91, refused=1)
        self.set_budget()
        for verb in ("publish", "ask", "answer", "go"):
            self.door(verb, 0, job=repair)
        self.keeper_record(job=repair, rule="REFUSED_IDLE", quiet=False, passed=91, refused=1)
        self.assertEqual(self.door("wait", 0, job=repair),
                         "BUDGET spent: Reminders used is 1, more than the limit of 0.")
        self.assertIn(f"{repair} paused: budget", self.door("status", 0, job=None))
        self.assertNotIn(f"{JOB} paused: budget", self.door("status", 0, job=None))

    def test_reviewed_video_job_keeps_last_result_and_wakes_without_restart(self):
        wake = self.wake_fixture()
        (self.home / "wake-ready").touch()
        self.video_plan()
        path = self.resume_fixture(line_guard=[None, 3])
        site = self.clone / BUILD / "site"
        site.mkdir()
        (site / "index.html").write_text("original page")
        self.pass_gate()
        self.door("review", 0)
        self.finish_review()
        result = self.door("result", 0).splitlines()
        self.assertIn("VIDEO missing", result)
        self.assertTrue(result[-1].startswith("REVIEW PASS "), result)
        self.assertIn(f"last result {result[-1]}", self.door("status", 0))
        self.release("person")
        self.assertEqual(self.door("resume", 0, job=None), "Nothing to resume")
        self.assertEqual(len(json.loads(path.read_text())["runs"]), 1)
        self.assertEqual(wake.read_text().splitlines(), ['["one argument"]'])
        self.set_budget()
        self.keeper_record(rule="REFUSED_IDLE", quiet=False, passed=91, refused=1)
        self.assertEqual(self.door("wait", 0), "NEEDS VIDEO: run video")
        saved = self.door("video", 0)
        self.assertTrue(self.door("result", 0).endswith("DONE"))
        self.assertEqual(self.door("wait", 0), "DONE: run result")
        self.release("line_guard")
        alarm = "ALARM line_guard exit 3 line_guard detail"
        self.assertEqual(self.door("wait", 0), f"{alarm}: run result")
        self.assertEqual(self.door("result", 0).splitlines()[-2:], [saved, alarm])
        self.assertIn(f"last result {alarm}", self.door("status", 0))
        self.assertEqual(self.door("resume", 0, job=None), "Nothing to resume")
        self.assertEqual(len(json.loads(path.read_text())["runs"]), 1)
        self.assertEqual(wake.read_text().splitlines(), ['["one argument"]'] * 2)

    def test_test_plan_check_diagnostics_and_ownership(self):
        line = f"{TASK}: {BUILD}/tests/test_check.py"
        self.assertEqual(self.door("check", 0).splitlines(), [line, "Tasks: 1", "PLAN OK"])
        self.rows(self.row | {"done": "true"})
        self.assertIn(f"{TASK}: NO TEST", self.door("check", 2).splitlines())
        self.assertIn(f"{TASK}: NO TEST", self.door("publish", 2).splitlines())
        (self.plan / "tasks.json").write_text("[")
        self.assertIn("Cannot read a valid nonempty task list.", self.door("check", 2))
        for name in ("TEST-PLAN.txt", "test-plan.txt", "TEST-PLAN.txt/"):
            self.rows(self.row | {"files": [f"{BUILD}/{name}"]})
            self.assertIn("files entry", self.door("check", 2))
        self.rows(self.row)
        output = self.plan / "TEST-PLAN.txt"
        output.write_text("different\n")
        tip = self.tip()
        self.assertIn("TEST-PLAN.txt", self.door("publish", 2))
        self.assertEqual(self.tip(), tip)
        output.write_text(f"{line}\nTasks: 1\n")
        self.assertIn("PUBLISHED", self.door("publish", 0))

    def test_publish_commits_test_plan_with_spec_and_ask_names_it(self):
        self.door("publish", 0)
        commit = self.tip()
        spec, plan = [f"{BUILD}/{name}" for name in ("SPEC.md", "TEST-PLAN.txt")]
        files = self.git(self.remote, "diff-tree", "--no-commit-id", "--name-only",
                         "-r", commit).splitlines()
        self.assertIn(spec, files)
        self.assertIn(plan, files)
        self.assertEqual(self.git(self.remote, "show", f"{commit}:{plan}"),
                         f"{TASK}: {BUILD}/tests/test_check.py\nTasks: 1")
        self.assertFalse((self.plan / "TEST-PLAN.txt").exists())
        self.assertIn("already there", self.door("publish", 0))
        self.assertEqual(self.tip(), commit)
        self.door("ask", 0)
        self.assertIn("The test plan is in TEST-PLAN.txt.", self.calls()[-1][2])

    def test_existing_publish_without_test_plan_still_reaches_done(self):
        # Produce a published receipt in the earlier format.
        with patch.object(popcorn_door.Door, "test_plan"):
            self.timed_door("publish")
        commit = self.tip()
        self.assertIn("already there", self.door("publish", 0))
        self.assertEqual(self.tip(), commit)
        self.door("ask", 0)
        self.assertNotIn("TEST-PLAN.txt", self.calls()[-1][2])
        self.door("answer", 0)
        self.controls(**{name: [None, 0] for name in popcorn_door.WORKERS})
        self.door("go", 0)
        self.assertEqual(self.door("resume", 0, job=None), "Nothing to resume")
        self.pass_gate()
        self.door("review", 0)
        self.finish_review()
        self.assertEqual(self.door("wait", 0), "DONE: run result")
        self.assertTrue(self.door("result", 0).endswith("DONE"))
        self.assertIn("last result DONE", self.door("status", 0))
        self.assertEqual(self.door("stop", 0), f"STOPPED {JOB}")


if __name__ == "__main__":
    unittest.main()
