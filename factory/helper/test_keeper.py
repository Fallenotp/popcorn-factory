"""The keeper's contract, with local Git refs and simulated sender subprocesses."""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import keeper

MIN = 60
SIGN_IN_NOTICE = "Slack needs you to sign in again."
T0 = 1_000_000
HERE = Path(__file__).parent
ADDER = HERE / "add_task_rows.py"


class SendLockTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lock = self.root / "dot.lock"
        for name in ("keeper.py", "popcorn_settings.py"):
            shutil.copyfile(HERE / name, self.root / name)
        (self.root / "slack_window.py").write_text('''
import json, os, sys
from pathlib import Path
state = Path(sys.argv[2]).parent
assert state.parent.joinpath("dot.lock").is_dir()
state.joinpath("typing").touch()
if os.environ["TEST_SEND_MODE"] == "hold":
    sys.stdin.buffer.read(1)
print(json.dumps({"pressed": True, "at": 123}))
''')
        (self.root / "send.py").write_text('''
import json, os, signal, sys, time
from pathlib import Path
import keeper
state = Path(sys.argv[1])
mode = os.environ["TEST_SEND_MODE"] = sys.argv[2]
keeper.DOT_LOCK = state.parent / "dot.lock"
if mode == "mkdir":
    mkdir = Path.mkdir
    def crash_after_mkdir(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if path == keeper.DOT_LOCK:
            os.kill(os.getpid(), signal.SIGKILL)
    Path.mkdir = crash_after_mkdir
elif mode.startswith("umask-"):
    os.umask(int(mode.split("-")[1], 8))
if mode == "park":
    run = keeper.subprocess.run
    def park(*args, **kwargs):
        run(*args, **kwargs)
        print("child exited", flush=True)
        signal.pause()
    keeper.subprocess.run = park
result = keeper.send_to_dot("test", state)
if mode == "wait" and result["result"] == "Dot is locked by another job":
    print("busy", flush=True)
    while result["result"] == "Dot is locked by another job":
        time.sleep(0.02)
        result = keeper.send_to_dot("test", state)
print(json.dumps(result), flush=True)
''')

    def start_sender(self, name, mode):
        state = self.root / name
        state.mkdir()
        child = subprocess.Popen([sys.executable, "-B", str(self.root / "send.py"), str(state), mode],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)

        def cleanup():
            child.stdin.close()
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
            child.stdout.close()

        self.addCleanup(cleanup)
        return child

    def read_sender(self, child):
        self.assertTrue(select.select([child.stdout], [], [], 10)[0], "sender gave no result")
        return child.stdout.readline()

    def kill_sender(self, child):
        child.kill()
        self.assertEqual(child.wait(timeout=10), -signal.SIGKILL)

    def test_killed_sender_keeps_lock_until_typing_child_exits(self):
        owner = self.start_sender("owner", "hold")
        started = self.root / "owner" / "typing"
        deadline = time.monotonic() + 10
        while not started.exists():
            self.assertLess(time.monotonic(), deadline, "typing did not start")
            time.sleep(0.02)
        self.kill_sender(owner)
        waiter = self.start_sender("next", "wait")
        self.assertEqual(self.read_sender(waiter), b"busy\n")
        self.assertFalse((self.root / "next" / "typing").exists())
        owner.stdin.close()
        self.assertEqual(json.loads(self.read_sender(waiter))["result"], "awaiting Slack reply")
        self.assertFalse(self.lock.exists())

    def test_sigkill_immediately_after_mkdir_allows_next_sender(self):
        sidecar = self.root / "dot.lock.popcorn"
        sidecar.write_text("an old lock record\n")
        owner = self.start_sender("owner", "mkdir")
        self.assertEqual(owner.wait(timeout=10), -signal.SIGKILL)
        self.assertFalse((self.root / "owner" / "typing").exists())
        next_sender = self.start_sender("next", "once")
        self.assertEqual(json.loads(self.read_sender(next_sender))["result"],
                         "awaiting Slack reply")
        self.assertFalse(self.lock.exists())
        self.assertEqual(sidecar.read_bytes(), b"")

    def test_umask_that_obscures_lock_mode_sends_nothing(self):
        for mask in ("067", "077"):
            with self.subTest(mask=mask):
                sender = self.start_sender(mask, f"umask-{mask}")
                self.assertIn("umask", json.loads(self.read_sender(sender))["result"])
                self.assertFalse((self.root / mask / "typing").exists())
                self.assertFalse(self.lock.exists())

    def test_killed_sender_with_child_gone_allows_only_one_contender_to_type(self):
        owner = self.start_sender("owner", "park")
        self.assertEqual(self.read_sender(owner), b"child exited\n")
        self.kill_sender(owner)
        contenders = [self.start_sender(name, "hold") for name in ("first", "second")]
        ready, _, _ = select.select([child.stdout for child in contenders], [], [], 10)
        self.assertEqual(len(ready), 1)
        loser, winner = sorted(contenders, key=lambda child: child.stdout not in ready)
        self.assertEqual(json.loads(self.read_sender(loser))["result"], "Dot is locked by another job")
        winner.stdin.close()
        self.assertEqual(json.loads(self.read_sender(winner))["result"], "awaiting Slack reply")
        self.assertFalse(self.lock.exists())

    def test_foreign_folder_replacing_crashed_lock_is_left_alone(self):
        owner = self.start_sender("owner", "park")
        self.assertEqual(self.read_sender(owner), b"child exited\n")
        self.kill_sender(owner)
        self.lock.rename(self.root / "old-lock")
        self.lock.mkdir()
        foreign = self.lock.stat()
        next_sender = self.start_sender("next", "once")
        self.assertEqual(json.loads(self.read_sender(next_sender))["result"], "Dot is locked by another job")
        self.assertEqual(self.lock.stat().st_ino, foreign.st_ino)


def write_settings(root):
    file = root / "settings.json"
    file.write_text(json.dumps({"sender_name": "Example Sender", "dot_name": "example-helper",
                                "lock_dir": str(root / "dot.lock")}))
    return str(file)


def facts(a="none", b="none", c="none", strays=(), tips=(), since=None):
    since = since or {}
    kinds = {"a": a, "b": b, "c": c}
    return {"tasks": [{"id": "a", "needs": []}, {"id": "b", "needs": []}, {"id": "c", "needs": ["a", "b"]}],
            "status": {i: {"kind": k, "since": since.get(i, 0 if k == "none" else T0)} for i, k in kinds.items()},
            "strays": list(strays), "tips": list(tips), "started_at": T0,
            "fetched_at": T0, "now": T0, "first_seen": dict.fromkeys(kinds, T0)}


def said(rule, at, **more):
    return {"rule": rule, "at": at, "status": "ARRIVED", "tips": [], "strays": [], **more}


class RulesTest(unittest.TestCase):
    def test_decide_requires_fetch_at_or_before_observation(self):
        for stamp in (None, T0 + 1):
            with self.subTest(stamp=stamp):
                f = {**facts(strays=["tip"]), "now": T0}
                f.pop("fetched_at")
                if stamp is not None:
                    f["fetched_at"] = stamp
                self.assertIsNone(keeper.decide(f, T0 + MIN, []))

    def test_decide_requires_an_observation_timestamp(self):
        for invalid in (None, True):
            with self.subTest(invalid=invalid):
                f = {**facts(strays=["tip"]), "fetched_at": 0, "now": invalid}
                self.assertIsNone(keeper.decide(f, T0, []))
        f.pop("now")
        self.assertIsNone(keeper.decide(f, T0, []))

    def test_a_part_that_needs_another_is_late_after_ten_minutes_not_before(self):
        f = facts("passed", "passed")
        self.assertIsNone(keeper.decide(f, T0 + 10 * MIN, []))
        self.assertIn(": c.", keeper.decide(f, T0 + 10 * MIN + 1, [])[1])

    def test_a_first_part_is_late_after_twenty_minutes_not_before(self):
        self.assertIsNone(keeper.decide(facts(), T0 + 20 * MIN, []))
        self.assertIn(": a, b.", keeper.decide(facts(), T0 + 20 * MIN + 1, [])[1])

    def test_a_fresh_job_gets_no_message(self):
        self.assertIsNone(keeper.decide(facts(), T0 + 5 * MIN, []))

    def test_tasks_with_no_push_are_named_after_the_wait(self):
        rule, text = keeper.decide(facts(), T0 + 21 * MIN, [])
        self.assertEqual(rule, "READY_IDLE")
        self.assertIn("no push yet: a, b.", text)  # c still waits on a and b

    def test_the_ready_sentence_never_orders_a_second_agent_onto_a_task(self):
        # outside review: an agent that has worked 21 minutes without a push looks the same as an unstarted task
        self.assertIn("If an agent is already working on one, leave it alone.", keeper.MESSAGES["READY_IDLE"])

    def test_a_busy_line_is_left_alone(self):
        f = facts(b="unjudged", since={"b": T0 + 18 * MIN})
        self.assertIsNone(keeper.decide(f, T0 + 21 * MIN, []))

    def test_a_refused_task_left_alone_is_named_and_is_not_also_called_ready(self):
        f = facts(a="refused", b="passed", since={"a": T0 + 10 * MIN, "b": T0 + 10 * MIN})
        self.assertIsNone(keeper.decide(f, T0 + 20 * MIN, []))
        rule, text = keeper.decide(f, T0 + 26 * MIN, [])
        self.assertEqual(rule, "REFUSED_IDLE")
        self.assertIn("since: a.", text)
        self.assertNotIn("READY_IDLE", keeper._tripped(f, T0 + 90 * MIN, []))

    def test_a_refused_task_pushed_again_is_the_gates_turn(self):
        f = facts(a="unjudged", b="passed", since={"a": T0 + 12 * MIN, "b": T0 + 10 * MIN})
        self.assertIsNone(keeper.decide(f, T0 + 40 * MIN, []))
        self.assertEqual(keeper.gate_alarm(f, T0 + 40 * MIN), ["a"])
        self.assertEqual(keeper.gate_alarm(f, T0 + 15 * MIN), [])

    def test_a_refused_stray_gets_the_stop_sentence_once_per_tip(self):
        f = facts(strays=["tip1"])
        rule, text = keeper.decide(f, T0 + MIN, [])
        self.assertEqual(rule, "OFF_PLAN")
        self.assertEqual(text, keeper.MESSAGES["OFF_PLAN"])
        told = [said("OFF_PLAN", T0 + MIN, strays=["tip1"])]  # same second as the sighting: still counts as said
        self.assertNotIn("OFF_PLAN", keeper._tripped(f, T0 + 500 * MIN, told))
        self.assertIn("OFF_PLAN", keeper._tripped(facts(strays=["tip1", "tip2"]), T0 + 500 * MIN, told))

    def test_a_new_push_on_a_passed_task_is_not_silence(self):
        f = facts(a="passed", since={"a": T0})
        f["last_push"] = T0 + 38 * MIN
        self.assertIsNone(keeper.decide(f, T0 + 40 * MIN, []))
        self.assertEqual(keeper.decide(f, T0 + 60 * MIN, [])[0], "READY_IDLE")

    def test_limits_run_from_when_an_attempt_ended_and_a_clock_gone_backwards_says_nothing(self):
        tried = [{"rule": "READY_IDLE", "at": T0 + 21 * MIN, "until": T0 + 26 * MIN, "delivered": False}]
        self.assertIsNone(keeper.decide(facts(), T0 + 45 * MIN, tried))
        self.assertIsNotNone(keeper.decide(facts(), T0 + 47 * MIN, tried))
        ahead = [{"rule": "OFF_PLAN", "at": T0 + 900 * MIN, "delivered": False}]
        self.assertIsNone(keeper.decide(facts(), T0 + 100 * MIN, ahead))

    def test_one_delivered_nudge_with_no_push_and_the_keeper_goes_quiet(self):
        # research: nudging a stuck or out-of-allowance agent burns allowance and fixes nothing
        told = [said("READY_IDLE", T0 + 21 * MIN)]
        self.assertIsNone(keeper.decide(facts(), T0 + 200 * MIN, told))
        self.assertEqual(keeper.needs_a_person(facts(), T0 + 200 * MIN, told), ["a", "b", "c"])
        self.assertEqual(keeper.needs_a_person(facts(), T0 + 40 * MIN, told), [])

    def test_a_nudge_on_the_same_pass_that_saw_a_push_still_counts_toward_the_three(self):
        f = facts(a="refused", b="passed", since={"a": T0, "b": T0})
        f["last_push"] = T0 + 100 * MIN
        told = [said("REFUSED_IDLE", T0 + (100 + 21 * i) * MIN) for i in range(3)]  # the first at the push's own moment
        self.assertIsNone(keeper.decide(f, T0 + 900 * MIN, told))

    def test_attempts_count_for_the_limits_even_when_not_delivered(self):
        tried = [{"rule": "READY_IDLE", "at": T0 + 21 * MIN, "delivered": False}]
        self.assertIsNone(keeper.decide(facts(), T0 + 30 * MIN, tried))
        self.assertIsNotNone(keeper.decide(facts(), T0 + 42 * MIN, tried))
        now = T0 + 300 * MIN
        hour = [{"rule": "OFF_PLAN", "at": now - (i + 1) * 14 * MIN, "delivered": False} for i in range(keeper.MAX_PER_HOUR)]
        self.assertIsNone(keeper.decide(facts(), now, hour))
        run = [{"rule": "OFF_PLAN", "at": T0 + i * 90 * MIN, "delivered": False} for i in range(keeper.MAX_PER_RUN)]
        self.assertIsNone(keeper.decide(facts(), T0 + 5000 * MIN, run))

    def test_every_message_is_a_fixed_sentence_with_only_plain_ids_filled_in(self):
        cases = [facts(), facts(strays=["t"]), facts(a="refused", b="passed")]
        for f in cases:
            rule, text = keeper.decide(f, T0 + 40 * MIN, [])
            head, _, tail = keeper.MESSAGES[rule].partition("{ids}")
            self.assertTrue(text.startswith(head) and text.endswith(tail))
            middle = text[len(head):len(text) - len(tail)]
            self.assertTrue(re.fullmatch(r"([a-z0-9_-]{1,40})(, [a-z0-9_-]{1,40})*|", middle), middle)
            self.assertIn(keeper.MARKER, text)
            self.assertTrue(text.endswith(keeper.REPLY_REQUEST))


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


class FactsTest(unittest.TestCase):
    """read_facts against a real little repository shaped like the gate's checkout."""
    LINE = "factory/popcorn-line"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repo = root / "checkout"
        subprocess.run(["git", "init", "-q", "-b", self.LINE, str(self.repo)], check=True)
        origin = root / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
        git(self.repo, "remote", "add", "origin", str(origin))
        git(self.repo, "config", "user.email", "k@test")
        git(self.repo, "config", "user.name", "k")
        tasks = [{"id": "a", "needs": []}, {"id": "b", "needs": ["a"]}]
        self.put({"factory/tasks.json": json.dumps({"tasks": tasks})}, self.LINE)

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, files, branch, base=None):
        git(self.repo, "checkout", "-q", "-B", branch, *([base] if base else []))
        for rel, text in files.items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", branch)
        commit = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "push", "-q", "--force", "origin", f"HEAD:refs/heads/{branch}")
        return commit

    def verdict(self, task, verdict, commit, raw=None, as_task=None):
        body = raw or json.dumps({"task": as_task or task, "verdict": verdict, "commit": commit, "judged_at": "2026-12-23T19:15:03+00:00"})
        self.put({f"factory/verdicts/{task}.json": body}, self.LINE, "origin/" + self.LINE)

    def read(self, memory=None, now=T0):
        return keeper.read_facts(self.repo, self.LINE, {} if memory is None else memory, now)

    def test_a_tip_the_gate_already_refused_is_refused_not_unjudged(self):
        tip = self.put({"x.txt": "1"}, "dot/a", "origin/" + self.LINE)
        self.assertEqual(self.read()["status"]["a"]["kind"], "unjudged")
        self.verdict("a", "REFUSED", tip)
        self.assertEqual(self.read()["status"]["a"]["kind"], "refused")  # even though we first see the tip only now
        self.put({"x.txt": "2"}, "dot/a", "origin/dot/a")
        self.assertEqual(self.read()["status"]["a"]["kind"], "unjudged")

    def test_a_refusal_whose_branch_is_gone_or_moved_back_is_not_nagged_as_refused(self):
        memory = {}
        tip = self.put({"x.txt": "1"}, "dot/a", "origin/" + self.LINE)
        self.verdict("a", "REFUSED", tip)
        self.assertEqual(self.read(memory, now=100)["status"]["a"], {"kind": "refused", "since": 100})
        self.put({"x.txt": "2"}, "dot/a", "origin/dot/a")
        self.read(memory, now=5000)
        git(self.repo, "push", "-q", "--force", "origin", f"{tip}:refs/heads/dot/a")  # moved back to the refused commit
        self.assertEqual(self.read(memory, now=9000)["status"]["a"], {"kind": "refused", "since": 9000})
        git(self.repo, "push", "-q", "origin", ":refs/heads/dot/a")
        self.assertEqual(self.read(memory, now=9500)["status"]["a"]["kind"], "none")

    def test_a_tag_named_like_the_line_cannot_replace_the_plan(self):
        other = self.put({"factory/tasks.json": json.dumps({"tasks": [{"id": "evil", "needs": []}]})}, "side", "origin/" + self.LINE)
        git(self.repo, "tag", "origin/" + self.LINE, other)
        self.assertEqual([t["id"] for t in self.read()["tasks"]], ["a", "b"])

    def test_a_broken_verdict_for_a_task_on_the_plan_stops_the_pass(self):
        good = {"task": "a", "verdict": "PASSED", "commit": "c" * 40, "judged_at": "2026-12-23T19:15:03+00:00"}
        for raw in ("{not json", json.dumps({"verdict": "PASSED"}), json.dumps({**good, "judged_at": 5}),
                    json.dumps({**good, "judged_at": "2026-12-23"}), json.dumps({**good, "commit": ""}),
                    json.dumps({**good, "verdict": "MAYBE"}),
                    json.dumps({**good, "task": "b"})):  # another task's verdict copied under this task's name
            self.verdict("a", None, None, raw=raw)
            with self.assertRaises(keeper.BadFacts):
                self.read()

    def test_only_a_plain_json_file_named_for_the_task_counts_as_its_verdict(self):
        tip = self.put({"x.txt": "1"}, "dot/a", "origin/" + self.LINE)
        self.verdict("a", "REFUSED", tip)
        self.put({"factory/verdicts/a.txt": "PASSED", "factory/verdicts/a b.json": "{}",
                  "factory/verdicts/old-task.json": "{broken"}, self.LINE, "origin/" + self.LINE)
        self.assertEqual(self.read()["status"]["a"]["kind"], "refused")

    def test_verdicts_for_tasks_not_on_the_plan_do_not_count_as_passed_work(self):
        self.verdict("retired", "PASSED", "c" * 40)
        f = self.read()
        self.assertEqual(sorted(f["status"]), ["a", "b"])

    def test_a_plan_with_a_need_that_does_not_exist_or_an_odd_id_stops_the_pass(self):
        for tasks in ([{"id": "a", "needs": ["ghost"]}], [{"id": "Not Plain", "needs": []}], [{"id": "a"}, {"id": "a"}],
                      [{"id": ["a"]}], [{"id": "a", "needs": {}}]):
            self.put({"factory/tasks.json": json.dumps({"tasks": tasks})}, self.LINE, "origin/" + self.LINE)
            with self.assertRaises(keeper.BadFacts):
                self.read()

    def test_waits_run_from_when_the_keeper_saw_a_verdict_not_from_the_time_written_in_it(self):
        tip = self.put({"x.txt": "1"}, "dot/a", "origin/" + self.LINE)
        self.verdict("a", "REFUSED", tip)  # the file says 19:15 on Dec 23; the keeper sees it at 5000
        memory = {}
        self.assertEqual(self.read(memory, now=5000)["status"]["a"], {"kind": "refused", "since": 5000})
        self.assertEqual(self.read(memory, now=9000)["status"]["a"]["since"], 5000)

    def test_a_branch_pushed_then_removed_or_a_nested_one_still_counts_as_activity(self):
        memory = {}
        self.assertEqual(self.read(memory, now=100)["last_push"], 100)
        self.put({"n.txt": "1"}, "dot/helper/a", "origin/" + self.LINE)
        self.assertEqual(self.read(memory, now=200)["last_push"], 200)
        git(self.repo, "push", "-q", "origin", ":refs/heads/dot/helper/a")
        self.assertEqual(self.read(memory, now=300)["last_push"], 300)
        self.assertEqual(self.read(memory, now=400)["last_push"], 300)

    def test_git_timeout_reading_a_stray_verdict_stops_the_pass(self):
        self.verdict("stray", "REFUSED", "c" * 40)
        run = subprocess.run

        def time_out(command, **kwargs):
            if command[-1].endswith(":factory/verdicts/stray.json"):
                raise subprocess.TimeoutExpired(command, 60)
            return run(command, **kwargs)

        with patch.object(keeper.subprocess, "run", time_out):
            with self.assertRaisesRegex(keeper.BadFacts, "git show.*timed out"):
                keeper.read_facts(self.repo, self.LINE, {})

    def test_fact_observation_time_is_taken_after_ref_reads(self):
        self.put({"n.txt": "1"}, "dot/helper/a", "origin/" + self.LINE)
        with patch.object(keeper.time, "monotonic", return_value=T0 + 100):
            observed = keeper.read_facts(self.repo, self.LINE, {"started_at": T0 - 3600})
        self.assertEqual(observed["last_push"], T0 + 100)
        self.assertIsNone(keeper.decide(observed, T0 + 601, []))

    def test_strays_need_the_gates_refusal_and_old_or_nested_ones_are_not_this_jobs(self):
        old = self.put({"o.txt": "1"}, "dot/old-stray", "origin/" + self.LINE)
        self.verdict("old-stray", "REFUSED", old)
        memory = {}
        self.assertEqual(self.read(memory)["strays"], [])  # there before the keeper's first pass
        new = self.put({"n.txt": "1"}, "dot/new-stray", "origin/" + self.LINE)
        self.put({"n.txt": "1"}, "dot/deep/er", "origin/" + self.LINE)
        f = self.read(memory, now=T0 + 500)
        self.assertEqual(f["strays"], [])  # pushed, but the gate has not refused it yet
        self.assertEqual(f["last_push"], T0 + 500)  # ...and an off-plan push still counts as "not silent"
        self.verdict("new-stray", "REFUSED", new)
        self.assertEqual(self.read(memory)["strays"], ["new-stray:" + new])
        git(self.repo, "push", "-q", "origin", f"{old}:refs/heads/dot/Twin")  # a NEW off-plan branch at an old one's commit
        self.verdict("Twin", "REFUSED", old)
        self.assertEqual(self.read(memory)["strays"], ["Twin:" + old, "new-stray:" + new])
        git(self.repo, "push", "-q", "origin", f"{new}:refs/heads/dot/\u00c9lan")  # the gate judges this name too
        self.verdict("\u00c9lan", "REFUSED", new)
        self.assertIn("\u00c9lan:" + new, self.read(memory)["strays"])


    def tick(self, *, watch=False):
        state = Path(self.tmp.name) / ("watch" if watch else "live")
        state.mkdir(exist_ok=True)
        args = argparse.Namespace(repo=self.repo, line=self.LINE, send=not watch,
                                  watch=watch, run_gate=None, loop=60)
        if not hasattr(self, "sent"):
            self.sent = []
        def send(message, _):
            self.sent.append(message)
            return {"result": "test sender"}
        with patch.object(keeper, "boot_id", return_value="boot"), patch("builtins.print"):
            return keeper.tick(args, state, send)

    def complete(self):
        for task in ("a", "b"):
            self.verdict(task, "PASSED", "c" * 40)

    def test_each_read_fetches_current_origin_before_using_local_refs(self):
        self.complete()
        self.assertEqual(self.tick()["passed"], 2)
        before = git(self.repo, "rev-parse", "origin/" + self.LINE)
        self.put({"factory/tasks.json": json.dumps({"tasks": [{"id": "a"}, {"id": "new"}]})},
                 self.LINE, before)
        git(self.repo, "update-ref", "refs/remotes/origin/" + self.LINE, before)
        observed = keeper.read_facts(self.repo, self.LINE, {})
        self.assertEqual([t["id"] for t in observed["tasks"]], ["a", "new"])
        self.assertLessEqual(observed["fetched_at"], observed["now"])

    def test_failed_fetches_discard_facts_and_escalate_until_success(self):
        self.tick()
        self.complete()
        self.assertNotIn("rule", self.tick())
        with patch.object(keeper, "decide", wraps=keeper.decide) as decide:
            run = subprocess.run

            def fail(command, **kwargs):
                if command[3:6] == ["fetch", "--prune", "origin"]:
                    self.assertGreater(kwargs["timeout"], 0)
                    if timeout:
                        raise subprocess.TimeoutExpired(command, kwargs["timeout"])
                    return subprocess.CompletedProcess(command, 1, "", "fetch failed")
                self.assertNotEqual(command[0], "git", "read Git facts after a failed fetch")
                return run(command, **kwargs)

            with patch.object(keeper.subprocess, "run", fail):
                for count, timeout in enumerate((False, True, False), 1):
                    entry = self.tick()
                    self.assertIn("FETCH FAILED", json.dumps(entry))
                    log = Path(self.tmp.name) / "live" / "keeper-log.jsonl"
                    self.assertIn("FETCH FAILED", log.read_text().splitlines()[-1])
                    self.assertEqual(bool(entry.get("needs_a_person")), count == 3)
                    self.assertNotIn("tasks", entry)
                    self.assertEqual(self.sent, [])
                decide.assert_not_called()
            self.assertNotIn("rule", self.tick())
            with patch.object(keeper.subprocess, "run", fail):
                self.assertFalse(self.tick().get("needs_a_person"))

    def test_new_task_waits_from_its_first_observation(self):
        self.verdict("a", "PASSED", "c" * 40)
        self.verdict("b", "PASSED", "c" * 40)
        with patch.object(keeper.time, "monotonic", return_value=T0) as clock:
            self.tick()
            clock.return_value += keeper.READY_WAIT + 1
            self.put({"factory/tasks.json": json.dumps({"tasks": [
                {"id": "a"}, {"id": "b"}, {"id": "new", "needs": ["a"]}]})},
                self.LINE, "origin/" + self.LINE)
            self.assertNotIn("rule", self.tick())
            self.assertEqual(self.sent, [])
            clock.return_value += keeper.NEEDS_WAIT  # "new" needs "a"
            self.assertNotIn("rule", self.tick())
            clock.return_value += 1
            self.assertEqual(self.tick()["rule"], "READY_IDLE")
            self.assertIn("no push yet: new.", self.sent[0])

    def test_sigterm_releases_dot_lock(self):
        state = Path(self.tmp.name)
        child_code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
import keeper
import signal
state = Path(sys.argv[sys.argv.index("--state") + 1])
def run(*args, **kwargs):
    print("locked", flush=True)
    signal.pause()
keeper.subprocess.run = run
keeper.tick = lambda *args: keeper.send_to_dot("test", state)
keeper.main()
"""
        with subprocess.Popen([sys.executable, "-I", "-B", "-c", child_code, str(HERE.resolve()),
                               "--repo", str(self.repo), "--state", str(state),
                               "--settings", write_settings(state)], stdout=subprocess.PIPE) as child:
            try:
                self.assertTrue(select.select([child.stdout], [], [], 10)[0])
                self.assertEqual(child.stdout.readline(), b"locked\n")
                self.assertTrue((state / "dot.lock").is_dir())
                child.send_signal(signal.SIGTERM)
                self.assertEqual(child.wait(timeout=10), 128 + signal.SIGTERM)
                self.assertFalse((state / "dot.lock").exists())
            finally:
                if child.poll() is None:
                    child.kill()

    def test_first_pass_records_facts_without_deciding_or_sending(self):
        state = Path(self.tmp.name) / "live"
        state.mkdir()
        keeper.append_ledger(state / "ledger.jsonl", {"rule": "OFF_PLAN", "at": T0, "pending": True})
        with (patch.object(keeper, "decide", wraps=keeper.decide) as decide,
              patch.object(keeper, "check_reply") as check_reply):
            entry = self.tick()
        self.assertEqual(entry["tasks"], 2)
        self.assertNotIn("rule", entry)
        decide.assert_not_called()
        check_reply.assert_not_called()
        self.assertEqual(self.sent, [])
        self.assertTrue((state / "memory.json").is_file())

    def test_complete_line_only_logs_and_loop_waits_out_the_tail(self):
        self.tick()
        self.complete()
        state = Path(self.tmp.name) / "live"
        argv = ["keeper.py", "--repo", str(self.repo), "--state", str(state), "--loop", "60", "--send",
                "--settings", write_settings(Path(self.tmp.name))]

        now = T0

        def advance(seconds):
            nonlocal now
            self.assertLessEqual(now - T0, keeper.TAIL)
            now += seconds

        with (patch.object(sys, "argv", argv), patch.object(keeper.signal, "signal"),
              patch.dict(os.environ), patch.object(keeper, "DOT_LOCK"),
              patch.object(keeper, "boot_id", return_value="boot"), patch("builtins.print"),
              patch.object(keeper, "time", argparse.Namespace(monotonic=lambda: now, sleep=advance)),
              patch.object(keeper.subprocess, "run", wraps=subprocess.run) as run):
            keeper.main()
        self.assertTrue(all(call.args[0][0] == "git" for call in run.call_args_list))
        self.assertEqual(keeper.read_attempts(state / "ledger.jsonl"), [])
        self.assertGreater(now - T0, keeper.TAIL)
        entries = [json.loads(line) for line in (state / "keeper-log.jsonl").read_text().splitlines()]
        self.assertTrue(entries)
        self.assertTrue(all(entry["passed"] == entry["tasks"] == 2 and "rule" not in entry for entry in entries))
        self.assertEqual(self.sent, [])


class GateAfterTest(unittest.TestCase):
    LINE = FactsTest.LINE
    put = FactsTest.put
    verdict = FactsTest.verdict

    def setUp(self):
        FactsTest.setUp(self)
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "standby"
        self.state.mkdir()
        self.args = argparse.Namespace(repo=str(self.repo), line=self.LINE, send=False,
                                       run_gate="gate.py", gate_after=10, loop=60)
        self.now = T0
        self.gate_runs = 0
        self.on_gate = lambda: None
        run = subprocess.run

        def run_command(command, **kwargs):
            if command[:4] == [sys.executable, "-I", "gate.py", "poll"]:
                self.gate_runs += 1
                self.on_gate()
                return subprocess.CompletedProcess(command, 0)
            return run(command, **kwargs)

        self.enterContext(patch.object(keeper.subprocess, "run", run_command))
        self.enterContext(patch.object(keeper, "boot_id", return_value="boot"))
        self.enterContext(patch.object(keeper, "time", argparse.Namespace(monotonic=lambda: self.now)))
        self.enterContext(patch("builtins.print"))

    def tick(self, seconds=0):
        self.now += seconds
        return keeper.tick(self.args, self.state)

    def push(self, task, contents="1"):
        return self.put({"part.txt": contents}, "dot/" + task, "origin/" + self.LINE)

    def assembly(self, **inputs):
        self.put({"factory/verdicts/_assembly.json": json.dumps({"status": "REFUSED", "inputs": inputs})},
                 self.LINE, "origin/" + self.LINE)

    def log(self):
        return keeper.read_ledger(self.state / "keeper-log.jsonl")

    def test_new_tip_restarts_wait_and_only_stale_parts_are_logged(self):
        self.push("a")
        self.push("b")
        self.push("off-plan")
        self.push("nested/name")
        self.assertEqual(self.tick()["tasks"], 2)
        self.assertNotIn("took_over", self.tick(9))
        self.push("b", "new")
        self.assertEqual(self.tick(1)["took_over"], ["a"])
        self.assertEqual(self.gate_runs, 1)
        self.assertEqual([e["took_over"] for e in self.log() if "took_over" in e], [["a"]])
        self.assertEqual(self.tick(10)["took_over"], ["a", "b"])

    def test_answered_tips_and_parked_parts_do_not_trigger_takeover(self):
        old = self.push("a")
        current = self.push("a", "new")
        parked = self.push("b")
        self.tick()
        self.verdict("a", "REFUSED", current)
        self.verdict("b", "PARKED", parked)
        self.push("b", "new")
        self.assertNotIn("took_over", self.tick(10))
        self.verdict("a", None, None, raw=json.dumps({
            "task": "a", "verdict": "PASSED", "commit": old,
            "judged_at": "2026-12-23T19:15:03+00:00", "refused_after_pass": [current],
        }))
        self.assertNotIn("took_over", self.tick())
        self.assertEqual(self.gate_runs, 0)
        self.push("a", "another")
        self.assertNotIn("took_over", self.tick())
        self.assertEqual(self.tick(10)["took_over"], ["a"])

    def test_clock_rollback_rebases_wait_and_positive_wait_survives_passes(self):
        self.push("a")
        self.tick()
        self.assertNotIn("took_over", self.tick(-100))
        self.assertNotIn("took_over", self.tick(9))
        self.assertEqual(self.tick(1)["took_over"], ["a"])

    def test_fetch_failure_does_not_run_gate_even_after_wait(self):
        part = self.push("a")
        self.tick()
        origin = git(self.repo, "remote", "get-url", "origin")
        git(self.repo, "remote", "set-url", "origin", str(self.state / "missing.git"))
        self.assertIn("FETCH FAILED", self.tick(10)["bad_facts"])
        self.assertEqual(self.gate_runs, 0)
        git(self.repo, "remote", "set-url", "origin", origin)
        self.on_gate = lambda: self.verdict("a", "PASSED", part)
        entry = self.tick()
        self.assertEqual(entry["took_over"], ["a"])
        self.assertEqual(entry["passed"], 1)

    def test_whole_build_waits_three_times_as_long_for_each_input_set(self):
        self.verdict("a", "PASSED", "a" * 40)
        self.tick()
        self.assertNotIn("took_over", self.tick(30))
        self.verdict("b", "PASSED", "b" * 40)
        self.assertEqual(self.tick()["passed"], 2)
        self.assertNotIn("took_over", self.tick(29))
        self.verdict("b", "PASSED", "c" * 40)
        self.assembly(a="a" * 40, b="b" * 40)
        self.assertNotIn("took_over", self.tick(1))
        self.assertNotIn("took_over", self.tick(29))
        self.assertEqual(self.tick(1)["took_over"], "whole build")
        self.assembly(b="c" * 40, a="a" * 40)
        self.assertNotIn("took_over", self.tick(30))
        self.assertEqual(self.gate_runs, 1)

    def test_loop_remains_available_past_normal_tail_for_assembly(self):
        self.verdict("a", "PASSED", "a" * 40)
        self.verdict("b", "PASSED", "b" * 40)
        self.on_gate = lambda: self.assembly(a="a" * 40, b="b" * 40)
        settings = write_settings(Path(self.tmp.name))
        argv = ["keeper.py", "--repo", str(self.repo), "--state", str(self.state), "--settings", settings,
                "--run-gate", "gate.py", "--gate-after", "10", "--loop", "5"]

        def advance(seconds):
            self.assertLess(self.now - T0, 60)
            self.now += seconds

        with (patch.object(sys, "argv", argv), patch.object(keeper.signal, "signal"),
              patch.object(keeper.time, "sleep", advance, create=True), patch.object(keeper, "DOT_LOCK"),
              patch.object(keeper, "TAIL", 10), patch.dict(os.environ)):
            keeper.main()
        self.assertEqual(self.gate_runs, 1)
        self.assertEqual([e.get("took_over") for e in self.log()].count("whole build"), 1)

    def test_zero_wait_takes_over_and_logs_on_first_pass(self):
        self.args.gate_after = 0
        self.push("a")
        self.assertEqual(self.tick()["took_over"], ["a"])
        self.assertEqual(self.log()[-1]["took_over"], ["a"])

    def test_observer_waits_for_remote_without_local_judging_or_publication(self):
        self.args.run_gate = self.args.gate_after = None
        part_a = self.push("a")
        part_b = self.push("b")
        origin = self.repo.parent / "origin.git"
        line_tip = git(origin, "rev-parse", self.LINE)

        self.assertEqual(self.tick()["passed"], 0)
        self.assertEqual(self.tick(keeper.GATE_WAIT + 1)["gate_late"], ["a", "b"])
        self.assertEqual(self.gate_runs, 0)
        self.assertEqual(git(origin, "rev-parse", self.LINE), line_tip)
        self.assertFalse((self.repo / "factory/verdicts").exists())

        self.verdict("a", "PASSED", part_a)
        self.verdict("b", "PASSED", part_b)
        remote_tip = git(origin, "rev-parse", self.LINE)
        self.assertEqual(self.tick()["passed"], 2)
        self.assertEqual(self.tick(3 * 180 + 1)["passed"], 2)
        self.assertEqual(self.gate_runs, 0)
        self.assertEqual(git(origin, "rev-parse", self.LINE), remote_tip)
        self.assertFalse((self.repo / "factory/verdicts/_assembly.json").exists())

    def test_without_gate_after_gate_runs_even_with_no_pending_tips(self):
        del self.args.gate_after
        self.assertNotIn("took_over", self.tick())
        self.assertNotIn("took_over", self.tick())
        self.assertEqual(self.gate_runs, 2)


class TickTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.args = argparse.Namespace(repo="unused", line="line", send=True, watch=False, run_gate=None, loop=60)
        self.now = T0 + 40 * MIN
        self.boot_id = keeper.boot_id
        self.wall = 1_800_000_000
        self.facts = facts()
        self.dot = (0, {"pressed": True, "at": self.wall})
        self.slack = (0, {"reply": None})
        self.commands = []
        self.ledger = self.state / "ledger.jsonl"
        for name, value in {
            "boot_id": lambda: "boot",
            "read_facts": self.read_facts,
            "DOT_LOCK": self.state / "dot.lock",
        }.items():
            self.enterContext(patch.object(keeper, name, value))
        self.enterContext(patch("builtins.print"))
        self.enterContext(patch.object(keeper.time, "monotonic", lambda: self.now))
        self.enterContext(patch.object(keeper.subprocess, "run", self.run_command))

        self.tick()  # First pass records the plan.
        self.now += 1
        self.facts = facts(a="unjudged", b="unjudged", strays=["stray:tip"])

    def read_facts(self, repo, line, memory, now):
        memory.setdefault("started_at", T0)
        return {**self.facts, "now": self.now, "fetched_at": self.now}

    def run_command(self, args, **kwargs):
        stderr = ""
        self.commands.append(args)
        self.assertEqual(Path(args[1]).name, "slack_window.py")
        if args[2] == "deliver":
            self.assertTrue(keeper.DOT_LOCK.is_dir())
            self.assertEqual(kwargs["timeout"], 360)
            self.assertEqual(args[2:], ["deliver", str(self.state / "outgoing.txt"), keeper.MARKER])
            text = ("On the Popcorn factory line a branch was pushed that is not a task in factory/tasks.json, "
                    "and the gate refused it. Stop that work now. Do only the tasks in factory/tasks.json, "
                    "on branches named dot/<task id>. Do not add tasks. "
                    "Answer in the Slack DM in one line that starts with the word KEEPER.")
            if getattr(self.args, "project", None):
                text += " Project Maple Studio, branch line. Job example-job."
                match = re.fullmatch(re.escape(text) + r" Put the code ([A-Z0-9]{6}) in your answer.\n",
                                     Path(args[3]).read_text())
                self.assertIsNotNone(match)
                self.reply_code = match[1]
                self.assertRegex(self.reply_code, r"[A-Z]")
                self.assertRegex(self.reply_code, r"[0-9]")
                self.assertNotRegex(self.reply_code, r"[01ILO]")
                self.assertEqual(self.attempts()[-1]["code"], self.reply_code)
            else:
                self.assertEqual(Path(args[3]).read_text(), text + "\n")
            booked = self.attempts()[-1]
            self.assertEqual((booked["at"], booked["status"]), (self.now, "UNKNOWN"))
            self.assertNotIn("until", booked)
            if isinstance(self.dot, Exception):
                raise self.dot
            code, output = self.dot
            stderr = getattr(self, "dot_stderr", "")
        elif args[2] == "last-reply":
            self.assertEqual(kwargs["timeout"], 150)
            if isinstance(self.slack, Exception):
                raise self.slack
            self.assertEqual(args[2:4], ["last-reply", "--after"])
            self.assertEqual(float(args[4]), self.dot[1].get("at", self.dot[1].get("unseen_at")))
            code_args = ["--code", self.reply_code] if getattr(self.args, "project", None) else []
            self.assertEqual(args[5:], ["--message", str(self.state / "outgoing.txt"), *code_args])
            code, output = self.slack
        else:
            self.fail(args)
        return subprocess.CompletedProcess(args, code, output if isinstance(output, str) else json.dumps(output), stderr)

    def tick(self):
        return keeper.tick(self.args, self.state)

    def attempts(self):
        return keeper.read_attempts(self.ledger)

    def sends(self):
        return [c for c in self.commands if len(c) > 2 and c[2] == "deliver"]

    def sign_in_alert(self):
        log = (self.state / "keeper-log.jsonl").read_bytes()
        notices = [item for line in log.splitlines()
                   for item in json.loads(line).get("needs_a_person", [])
                   if item == SIGN_IN_NOTICE]
        self.assertEqual(notices, [SIGN_IN_NOTICE])
        with patch("builtins.print") as announce:
            self.assertEqual(keeper.wait_for_person(self.state), 3)
        announce.assert_called_once()
        self.assertTrue(announce.call_args.args[0].endswith(" needs a person: " + SIGN_IN_NOTICE))

    def test_sign_in_notice_on_uncertain_send_uses_person_alarm_without_retry(self):
        self.dot = (6, {"unseen_at": self.wall})
        self.dot_stderr = SIGN_IN_NOTICE + "\n"
        self.tick()
        pending, = self.attempts()
        self.assertTrue(pending["unclear"])
        self.assertFalse(pending["pending"])
        self.assertEqual(pending["status"], "UNKNOWN")
        self.sign_in_alert()

        self.now += MIN
        self.slack = (7, "")
        self.tick()
        self.assertEqual(self.attempts(), [pending])
        self.assertEqual(len(self.sends()), 1)
        self.sign_in_alert()

    def test_signed_out_sends_alert_once_without_consuming_attempts_then_recover(self):
        for output in (SIGN_IN_NOTICE + "\n", "", "untrusted helper output"):
            self.dot = (7, output)
            self.tick()
            self.assertEqual(self.attempts(), [])
            self.now += MIN
        self.assertEqual(len(self.sends()), 3)
        self.sign_in_alert()
        self.assertNotIn("untrusted helper output", (self.state / "keeper-log.jsonl").read_text())

        self.dot = (0, {"pressed": True, "at": self.wall})
        self.assertEqual(self.tick()["result"], "awaiting Slack reply")
        self.assertTrue(self.attempts()[0]["pending"])
        self.assertEqual(len(self.attempts()), 1)
        _, notices = keeper.read_person_log((self.state / "keeper-log.jsonl").read_bytes())
        self.assertNotIn(SIGN_IN_NOTICE, notices)

    def test_signed_out_reply_alerts_once_without_expiring_or_sending_then_recovers(self):
        self.tick()
        pending = self.attempts()
        self.now += MIN
        self.slack = (7, SIGN_IN_NOTICE + "\n")
        self.tick()
        self.assertEqual(self.attempts(), pending)
        self.now += keeper.REPLY_WAIT
        self.slack = (7, "")
        self.facts = facts(a="passed", b="unjudged", strays=["stray:tip"])
        self.tick()
        self.assertEqual(self.attempts(), pending)
        self.sign_in_alert()

        self.slack = (0, {"ts": str(self.wall + 30), "text": "KEEPER ready"})
        self.tick()
        self.assertEqual(len(self.sends()), 1)
        finished, = self.attempts()
        self.assertEqual(finished["status"], "ARRIVED")
        self.assertFalse(finished["pending"])
        _, notices = keeper.read_person_log((self.state / "keeper-log.jsonl").read_bytes())
        self.assertNotIn(SIGN_IN_NOTICE, notices)

    def test_sign_in_while_checking_busy_box_reaches_same_alarm_without_a_send(self):
        self.dot = (3, "")
        self.tick()
        self.now += MIN

        def signed_out(args, **kwargs):
            self.assertEqual(args[2:], ["box"])
            return subprocess.CompletedProcess(args, 7, SIGN_IN_NOTICE + "\n", "")

        with patch.object(keeper.subprocess, "run", side_effect=signed_out) as box:
            self.tick()
        box.assert_called_once()
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual(self.attempts(), [])
        self.sign_in_alert()

    def test_only_a_later_slack_reply_proves_arrival(self):
        first = self.tick()
        self.assertEqual(first["result"], "awaiting Slack reply")
        self.assertFalse(first["quiet"])
        self.assertEqual(self.attempts()[0]["status"], "UNKNOWN")
        self.assertEqual(len(self.commands), 1)
        self.assertFalse(keeper.DOT_LOCK.exists())
        self.now += 60
        reply = "KEEPER " + "x" * 400
        self.slack = (0, {"ts": str(self.wall + 30), "text": reply})
        second = self.tick()
        self.assertTrue(second["quiet"])
        self.assertEqual(second["reply"], reply[:300])
        self.assertEqual(self.attempts()[0]["status"], "ARRIVED")
        self.assertNotIn("KEEPER", self.ledger.read_text())
        self.assertEqual(len(self.sends()), 1)

    def test_project_reminder_names_project_line_and_job_and_uses_its_code(self):
        self.args.project = "Maple Studio"
        self.args.job = "example-job"
        self.assertEqual(self.tick()["result"], "awaiting Slack reply")
        self.now += 60
        self.slack = (0, {"reply": None, "missing_code": True})
        self.tick()
        self.assertEqual(self.attempts()[0]["status"], "UNKNOWN")
        self.slack = (0, {"ts": str(self.wall + 30), "text": f"KEEPER ready [{self.reply_code}]"})
        self.tick()
        self.assertEqual(self.attempts()[0]["status"], "ARRIVED")

    def later(self, text, after):
        """Dot first answers something harmless, then this, in the same thread."""
        self.args.project, self.args.job = "Maple Studio", "example-job"
        self.tick()
        self.now += 60
        self.slack = (0, {"ts": str(self.wall + 30), "text": f"KEEPER {self.reply_code} checking"})
        self.tick()
        self.slack = (0, {"ts": str(self.wall + after), "text": text.format(code=self.reply_code)})
        return lambda: [json.loads(line)["reply"] for line in (self.state / "keeper-log.jsonl").read_text().splitlines()
                        if "BLOCKED" in json.loads(line).get("reply", "")]

    def test_blocked_said_after_a_first_answer_is_heard_once_and_in_full(self):
        blocked = self.later("KEEPER {code} BLOCKED a " + "x" * 900, 3600)
        for _ in range(4):
            self.now += keeper.LISTEN_EVERY
            self.tick()
        self.assertEqual(blocked(), [f"KEEPER {self.reply_code} BLOCKED a " + "x" * 900])
        self.assertEqual(self.attempts()[0]["status"], "ARRIVED")

    def test_listening_reads_seldom_and_leaves_other_answers_alone(self):
        blocked = self.later("KEEPER {code} started, not BLOCKED", 150)

        def reads():
            return sum(command[2] == "last-reply" for command in self.commands)

        before = reads()
        self.tick()
        self.assertEqual(reads(), before)
        self.now += keeper.LISTEN_EVERY
        self.tick()
        self.tick()
        self.assertEqual(reads(), before + 1)
        self.slack = (1, "")
        self.now += keeper.LISTEN_EVERY
        self.assertNotIn("slack_exit", self.tick())
        self.assertNotIn("started", (self.state / "keeper-log.jsonl").read_text())
        self.assertEqual((blocked(), self.attempts()[0]["status"]), ([], "ARRIVED"))

    def test_press_without_complete_look_still_requires_slack(self):
        self.dot[1]["seen"] = False
        first = self.tick()
        self.assertEqual(first["result"], "awaiting Slack reply")
        log = (self.state / "keeper-log.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(log[-1])["result"], "awaiting Slack reply")
        self.assertEqual(self.attempts()[0]["status"], "UNKNOWN")
        self.now += 60
        self.slack = (0, {"ts": str(self.wall + 30), "text": "KEEPER done"})
        self.tick()
        self.assertEqual(self.attempts()[0]["status"], "ARRIVED")
        self.assertEqual(len(self.sends()), 1)

    def test_old_and_unmarked_slack_replies_do_not_prove_arrival(self):
        self.tick()
        self.now += 60
        for ts, text in [(self.wall, "KEEPER old"), (self.wall + 10, "chatting")]:
            self.slack = (0, {"ts": str(ts), "text": text})
            self.assertNotIn("reply", self.tick())
        self.assertEqual(self.attempts()[0]["status"], "UNKNOWN")

    def test_two_missing_replies_stop_all_sending(self):
        self.tick()
        self.now += 179
        self.assertFalse(self.tick()["quiet"])
        self.assertEqual(self.attempts()[0]["status"], "UNKNOWN")
        self.now += 1
        self.tick()
        self.assertEqual(self.attempts()[0]["status"], "NOT ARRIVED")
        self.now += keeper.COOLDOWN
        self.dot = (0, {"pressed": True, "at": self.wall + self.now - T0})
        self.facts = facts(a="unjudged", b="unjudged", strays=["stray:tip", "second:tip"])  # a new reason to speak
        self.tick()
        self.now += 180
        self.slack = (0, {"ts": str(self.dot[1]["at"] + 181), "text": "KEEPER late"})
        self.assertIn("DOT_UNREACHED", self.tick()["needs_a_person"])
        self.assertEqual([a["status"] for a in self.attempts()], ["NOT ARRIVED"] * 2)
        self.now += 3600
        self.assertIn("DOT_UNREACHED", self.tick()["needs_a_person"])
        self.assertEqual(len(self.sends()), 2)

    def test_two_slack_failures_stay_unknown_and_raise_a_person(self):
        self.slack = (3, "NO KEY")
        for strays in (["stray:tip"], ["stray:tip", "second:tip"]):
            self.facts = facts(a="unjudged", b="unjudged", strays=strays)
            self.tick()
            self.now += 180
            self.tick()
            self.now += keeper.COOLDOWN
        self.assertIn("UNKNOWN", self.tick()["needs_a_person"])
        self.assertEqual([a["status"] for a in self.attempts()], ["UNKNOWN"] * 2)
        self.tick()
        self.assertEqual(len(self.sends()), 2)

    def test_nonzero_exit_logs_code_and_word_even_with_success_in_stdout(self):
        for code, word in [(4, "MISSING MARKER"), (5, "STILL IN BOX"), (10, "PRESS FAILED"),
                           (11, "WRONG WINDOW"), (8, "STALE DRAFT"), (9, "TYPE FAILED"),
                           (12, '{"pressed":true,"at":1800000000}')]:
            with self.subTest(code=code):
                self.ledger.unlink(missing_ok=True)
                self.commands.clear()
                self.dot = (code, word)
                result = self.tick()
                self.assertEqual((result["dot_exit"], result["dot_output"]), (code, word))
                self.assertEqual(self.attempts()[0]["status"], "NOT ARRIVED")
                self.assertFalse(result["quiet"])
                self.tick()
                self.assertEqual(len(self.sends()), 1)

    def test_zero_exit_without_valid_press_report_fails_closed(self):
        valid = {"pressed": True, "at": self.wall}
        for output in ("DELIVERED", "NOT DELIVERED", json.dumps(valid, indent=2), [],
                       {**valid, "pressed": 1}, {**valid, "at": True}, {**valid, "at": float("nan")},
                       {"pressed": True}):
            with self.subTest(output=output):
                self.ledger.unlink(missing_ok=True)
                self.commands.clear()
                self.dot = (0, output)
                first = self.tick()
                self.assertEqual(first["result"], "invalid press report")
                record = self.attempts()[0]
                self.assertEqual((record["status"], record["unclear"], record["pending"], "sent_at" in record),
                                 ("NOT ARRIVED", True, False, False))
                self.now += keeper.COOLDOWN  # the next pass: it may have gone, so it is not said again
                second = self.tick()
                self.assertNotIn("rule", second)
                self.assertEqual(len(self.sends()), 1)

    def test_two_sender_failures_raise_dot_unreached(self):
        self.dot = (5, "STILL IN BOX")
        self.tick()
        self.now += keeper.COOLDOWN
        self.assertIn("DOT_UNREACHED", self.tick()["needs_a_person"])
        self.now += 3600
        self.tick()
        self.assertEqual(len(self.sends()), 2)

    def test_busy_lock_is_preserved_and_prevents_all_sender_calls(self):
        keeper.DOT_LOCK.mkdir()
        self.tick()
        self.assertEqual(self.commands, [])
        self.assertTrue(keeper.DOT_LOCK.is_dir())

    def test_the_delivered_text_is_not_overwritten_while_a_reply_is_awaited(self):
        self.tick()
        delivered = (self.state / "outgoing.txt").read_text()
        self.assertEqual(delivered.strip(), keeper.MESSAGES["OFF_PLAN"])
        self.now += 60
        self.facts = facts("refused", "passed", "passed", strays=["new:stray"])
        self.tick()
        self.assertTrue(self.attempts()[-1]["pending"])
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual((self.state / "outgoing.txt").read_text(), delivered)

    def test_send_to_dot_only_runs_the_sender(self):
        result = self.tick()
        self.assertEqual(result["result"], "awaiting Slack reply")
        self.assertEqual(self.commands, self.sends())
        self.assertEqual(len(self.commands), 1)
        self.assertFalse(keeper.DOT_LOCK.exists())

    def assert_keeper_lock_is_released(self):
        with (self.state / "keeper.lock").open() as lock:
            keeper.fcntl.flock(lock, keeper.fcntl.LOCK_EX | keeper.fcntl.LOCK_NB)

    def test_dot_timeout_is_logged_and_releases_both_locks(self):
        with patch.object(keeper.subprocess, "run", side_effect=subprocess.TimeoutExpired("dot", 360)) as run:
            result = self.tick()
        self.assertFalse(keeper.DOT_LOCK.exists())
        self.assert_keeper_lock_is_released()
        self.assertIn("TIMEOUT", result["result"])
        self.assertIn("TIMEOUT", (self.state / "keeper-log.jsonl").read_text())
        self.assertEqual(run.call_args.kwargs["timeout"], 360)
        self.assertEqual(self.attempts()[0]["status"], "NOT ARRIVED")
        self.assertFalse(self.attempts()[0]["pending"])

    def test_slack_timeout_is_logged_and_releases_both_locks(self):
        sent = {"result": "awaiting Slack reply", "sent_at": str(self.wall)}
        keeper.tick(self.args, self.state, lambda *_: sent)
        self.now += keeper.REPLY_WAIT
        self.slack = subprocess.TimeoutExpired("slack", 150)
        self.tick()
        self.assertIn("TIMEOUT", (self.state / "keeper-log.jsonl").read_text())
        self.assertFalse(keeper.DOT_LOCK.exists())
        self.assert_keeper_lock_is_released()
        self.assertEqual(self.attempts()[0]["status"], "UNKNOWN")

    def test_arrival_ledger_failure_is_logged_without_claiming_arrival(self):
        sent = {"result": "awaiting Slack reply", "sent_at": str(self.wall)}
        keeper.tick(self.args, self.state, lambda *_: sent)
        self.now += 60
        self.slack = (0, {"ts": str(self.wall + 30), "text": "KEEPER stopped"})
        with patch.object(keeper, "append_ledger", side_effect=OSError("No space left")):
            keeper.tick(self.args, self.state)
        log = (self.state / "keeper-log.jsonl").read_text()
        self.assertNotIn("ARRIVED", log)
        self.assertIn("OSError: No space left", log)
        self.assertTrue(self.attempts()[0]["pending"])
        self.assertEqual(self.attempts()[0]["status"], "UNKNOWN")

    def test_slow_slack_check_uses_observation_time_but_never_sends_stale_facts(self):
        self.facts = facts("refused", "passed", "passed")
        keeper.tick(self.args, self.state, lambda *_: {"sent_at": str(self.wall)})
        self.now += 60
        observed_at = self.now
        self.facts = facts("unjudged", "unjudged", strays=["new:stray"])
        self.slack = (0, {"ts": str(self.wall + 30), "text": "KEEPER done"})
        check_reply = keeper.check_reply

        def slow_check(*args):
            self.now += 31
            return check_reply(*args)

        send = unittest.mock.Mock(return_value={"result": "test sender"})
        with patch.object(keeper, "check_reply", slow_check), patch.object(keeper, "decide", wraps=keeper.decide) as decide:
            keeper.tick(self.args, self.state, send)
        self.assertEqual(decide.call_args.args[1], observed_at)
        self.assertEqual(self.attempts()[0]["status"], "ARRIVED")
        send.assert_not_called()
        self.assertEqual(len(self.attempts()), 1)

    def test_slack_exception_blocks_an_otherwise_eligible_nudge(self):
        self.facts = facts("refused", "passed", "passed")
        keeper.tick(self.args, self.state, lambda *_: {"sent_at": str(self.wall)})
        self.now += keeper.REPLY_WAIT
        self.facts = facts(a="unjudged", b="unjudged", strays=["new:stray"])
        self.slack = OSError("Slack launch failed")
        self.assertIn("OSError: Slack launch failed", self.tick()["slack_error"])
        self.assertEqual(self.sends(), [])
        self.now += 1
        self.assertEqual(self.tick()["rule"], "OFF_PLAN")
        self.assertEqual(len(self.sends()), 1)

    def test_freshness_is_checked_again_after_recording_the_attempt(self):
        append = keeper.append_ledger

        def slow_write(path, attempt):
            append(path, attempt)
            self.now += 31

        with patch.object(keeper, "append_ledger", slow_write):
            self.assertEqual(self.tick()["result"], "facts expired")
        self.assertEqual(self.sends(), [])

    def slow_once(self):
        append, slowed = keeper.append_ledger, []

        def slow_write(path, attempt):
            append(path, attempt)
            if not slowed:
                slowed.append(True)
                self.now += 31

        return patch.object(keeper, "append_ledger", slow_write)

    def test_an_attempt_that_never_touched_slack_does_not_hold_the_rule(self):
        with self.slow_once():
            self.assertEqual(self.tick()["result"], "facts expired")
        self.assertEqual(keeper.read_attempts(self.ledger), [])
        self.now += 1
        self.assertEqual(self.tick()["result"], "awaiting Slack reply")
        self.assertEqual(len(self.sends()), 1)

    def test_a_lock_or_message_file_that_fails_is_not_a_maybe_sent_message(self):
        for name, broken in (("DOT_LOCK", self.state / "no-such-folder" / "dot.lock"), ("OUTGOING", "no/such.txt")):
            with self.subTest(name=name):
                self.ledger.unlink(missing_ok=True)
                with patch.object(keeper, name, broken):
                    self.tick()
                self.assertFalse(self.attempts()[0]["unclear"])
                self.assertEqual(self.commands, [])
                self.assertFalse((self.state / "dot.lock").exists())

    def unclear_attempt(self):
        self.facts = facts("parked", "unjudged", strays=["stray:tip"])
        keeper.tick(self.args, self.state, lambda *_: {"result": "send unclear", "unclear": True})
        self.now += keeper.UNCLEAR_WAIT

    def logged(self):
        return [json.loads(line) for line in (self.state / "keeper-log.jsonl").read_text().splitlines()]

    def test_send_unclear_keeps_the_tasks_that_need_a_person(self):
        self.unclear_attempt()
        self.tick()
        self.assertIn(["a", "SEND UNCLEAR"], [e.get("needs_a_person") for e in self.logged()])

    def test_dot_unreached_keeps_the_tasks_that_need_a_person(self):
        self.facts = facts("parked", "unjudged", strays=["stray:tip"])
        for index in (1, 2):
            keeper.append_ledger(self.ledger, dict(rule="OFF_PLAN", at=T0 + index, status="NOT ARRIVED", strays=[]))
        self.assertEqual(self.tick()["needs_a_person"], ["a", "DOT_UNREACHED"])

    def test_a_pass_that_breaks_later_does_not_lose_the_send_unclear_report(self):
        self.unclear_attempt()
        with patch.object(keeper, "decide", side_effect=RuntimeError("broke")):
            self.tick()
        self.now += 60
        self.tick()
        said = [e for e in self.logged() if "SEND UNCLEAR" in e.get("needs_a_person", [])]
        self.assertEqual(len(said), 1)

    def test_a_pass_that_breaks_later_does_not_lose_the_bad_wait_report(self):
        self.facts = {**facts(), "bad_waits": ["a"]}
        with patch.object(keeper, "read_attempts", side_effect=RuntimeError("broke")):
            self.tick()
        self.tick()
        self.assertEqual(sum("bad_ready_wait" in e for e in self.logged()), 1)

    def loop(self, passes=100):
        """Run main() --loop on the made-up facts. -> (did it end by itself, everything printed)"""
        class StillRunning(Exception):
            pass

        left, printed = [passes], []

        def sleep(seconds):
            self.now += seconds
            left[0] -= 1
            if not left[0]:
                raise StillRunning

        argv = ["keeper.py", "--repo", "r", "--state", str(self.state), "--loop", "60",
                "--settings", write_settings(self.state)]
        with patch.object(keeper.sys, "argv", argv), patch.object(keeper.signal, "signal"), \
                patch.dict(os.environ), patch.object(keeper, "DOT_LOCK"), \
                patch.object(keeper.time, "sleep", sleep), patch("builtins.print", lambda *a, **k: printed.append(a[0])):
            try:
                keeper.main()
            except StillRunning:
                return False, printed
        return True, printed

    def test_the_loop_ends_when_only_parked_work_is_left_and_says_which(self):
        self.facts = facts("parked", "passed")  # c waits on the parked a
        ended, printed = self.loop()
        self.assertTrue(ended)
        self.assertIn("parked", printed[-1])
        self.assertIn("a", json.loads(printed[-1])["parked"])
        self.assertNotIn("all passed", printed[-1])
        self.assertGreaterEqual(self.now - T0 - 40 * MIN, keeper.TAIL)

    def test_the_loop_goes_on_while_anything_can_still_move(self):
        for other in ("none", "refused", "unjudged"):
            with self.subTest(other=other):
                self.facts = facts("parked", other)
                self.assertFalse(self.loop()[0])

    def test_waiting_on_a_parked_task_counts_through_a_chain(self):
        tasks = [{"id": "p", "needs": []}, {"id": "q", "needs": ["p"]}, {"id": "r", "needs": ["q"]}]
        status = {i: {"kind": k, "since": 0} for i, k in (("p", "parked"), ("q", "none"), ("r", "none"))}
        self.assertEqual(keeper.halted({"tasks": tasks[::-1], "status": status}), ["p"])
        status["p"]["kind"] = "passed"
        self.assertEqual(keeper.halted({"tasks": tasks, "status": status}), [])

    def test_pass_logs_pre_send_errors_and_never_sends(self):
        for point, error in [("read_facts", OSError("git read failed")),
                             ("_tripped", RuntimeError("rule evaluation failed")),
                             ("append_ledger", OSError("ledger write failed"))]:
            with self.subTest(point=point), patch.object(keeper, point, side_effect=error):
                result = self.tick()
                self.assertIn(type(error).__name__, result["keeper_error"])
                self.assertIn(str(error), (self.state / "keeper-log.jsonl").read_text().splitlines()[-1])
                self.assertEqual(self.commands, [])
                self.assert_keeper_lock_is_released()

    def test_sender_exception_releases_lock_and_logs_failure(self):
        self.dot = OSError("launch failed")
        self.assertIn("sender error", self.tick()["result"])
        self.assertFalse(keeper.DOT_LOCK.exists())
        self.assertEqual(self.attempts()[0]["status"], "NOT ARRIVED")

    def test_ledger_append_failure_is_logged_and_never_sends(self):
        with patch.object(keeper, "append_ledger", side_effect=OSError("No space left")) as append:
            result = keeper.tick(self.args, self.state)
        append.assert_called_once()
        self.assertIn("No space left", result["keeper_error"])
        self.assertEqual(self.commands, [])

    def test_watch_and_dry_run_call_neither_sender(self):
        self.args.send = False
        self.assertEqual(self.tick()["result"], "dry run, not sent")
        self.args.watch = True
        self.assertEqual(self.tick()["result"], "watch only, NOT sent")
        self.assertNotIn("rule", self.tick())
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.commands, [])

    def test_run_cap_logs_that_a_nudge_is_still_owed(self):
        for index in range(keeper.MAX_PER_RUN):
            keeper.append_ledger(self.ledger, dict(rule="OFF_PLAN", at=T0 + index, status="ARRIVED",
                                                  arrived_at=T0 + index))
        result = self.tick()
        self.assertEqual(result["out_of_messages"], ["OFF_PLAN"])
        self.assertFalse(result["quiet"])
        self.assertEqual(self.commands, [])

    def test_startup_id_timeout_is_logged_as_bad_facts(self):
        with (patch.object(keeper, "boot_id", self.boot_id),
              patch.object(keeper.sys, "platform", "darwin"),
              patch.object(keeper.subprocess, "run", side_effect=subprocess.TimeoutExpired("sysctl", 20))):
            self.assertIn("start-up id", self.tick()["bad_facts"])

    def test_linux_startup_id_from_proc(self):
        boot = self.state / "boot_id"
        boot.write_text("linux-boot\n")
        with (patch.object(keeper.sys, "platform", "linux"),
              patch.object(keeper, "BOOT_ID_PATH", boot, create=True)):
            self.assertEqual(self.boot_id(), "linux-boot")
            boot.unlink()
            with self.assertRaisesRegex(keeper.BadFacts, "start-up id"):
                self.boot_id()

    def test_gate_timeout_is_logged_as_bad_facts(self):
        self.args.run_gate = "gate.py"
        with patch.object(keeper.subprocess, "run", side_effect=subprocess.TimeoutExpired("gate", 900)):
            self.assertIn("gate", self.tick()["bad_facts"])

    def test_wall_clock_jump_does_not_end_the_cooldown(self):
        self.dot = (11, "WRONG WINDOW")
        self.tick()
        with patch.object(keeper.time, "time", return_value=self.wall + 3601):
            self.now += 1
            self.assertNotIn("rule", self.tick())
        self.assertEqual(len(self.sends()), 1)

    def test_missing_memory_does_not_erase_the_attempt_cooldown(self):
        sent = []
        def sender(message, _):
            sent.append(message)
            return {"result": "wrong window"}

        self.facts = facts("refused", "passed", "passed")
        keeper.tick(self.args, self.state, sender)
        self.assertEqual(len(sent), 1)
        (self.state / "memory.json").unlink()
        self.now += 1
        self.assertNotIn("rule", keeper.tick(self.args, self.state, sender))
        self.now += 1
        self.assertNotIn("rule", keeper.tick(self.args, self.state, sender))
        self.assertEqual(len(sent), 1)
        self.now += keeper.COOLDOWN
        self.assertEqual(keeper.tick(self.args, self.state, sender)["rule"], "REFUSED_IDLE")
        self.assertEqual(len(sent), 2)

    def test_post_send_ledger_failure_cannot_turn_into_an_arrival_or_duplicate(self):
        append = keeper.append_ledger
        def append_once(path, entry):
            if "until" in entry:
                raise OSError("No space left")
            append(path, entry)

        with patch.object(keeper, "append_ledger", append_once):
            self.assertIn("keeper_error", keeper.tick(self.args, self.state))
        self.assertEqual(self.attempts()[0]["status"], "UNKNOWN")
        self.tick()
        self.assertEqual(len(self.sends()), 1)

    def test_attempt_end_and_reply_update_count_once(self):
        self.tick()
        self.now += 180
        self.slack = (0, {"ts": str(self.wall + 180), "text": "KEEPER stopped"})
        self.assertTrue(self.tick()["quiet"])
        self.assertEqual(len(self.ledger.read_text().splitlines()), 3)
        self.assertEqual(len(self.attempts()), 1)

    def test_restarted_mac_stops_the_run(self):
        self.tick()
        with patch.object(keeper, "boot_id", return_value="new boot"):
            self.assertIn("restarted", self.tick()["bad_facts"])
        self.assertEqual(len(self.sends()), 1)

    def test_stop_file_shows_even_when_facts_are_bad(self):
        (self.state / "sender-stopped").write_text("why")
        with patch.object(keeper, "read_facts", side_effect=keeper.BadFacts("no line")):
            result = self.tick()
        self.assertEqual(result["sender_stopped"], "why")
        self.assertIn("bad_facts", result)
        self.assertEqual(self.commands, [])

    def test_two_passes_at_once_and_only_one_runs(self):
        def sender(*_):
            self.assertEqual(self.tick(), {"skipped": "another keeper pass is running"})
            return {"result": "missing window"}

        keeper.tick(self.args, self.state, sender)
        self.assertEqual(len(self.attempts()), 1)


PLAN = [("a", []), ("b", ["a"]), ("c", ["a"]), ("d", ["b", "c"]), ("e", ["a"])]


def load_gate(path):
    sys.dont_write_bytecode = True  # never write into the gate's own folder
    spec = importlib.util.spec_from_file_location("real_gate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Job(unittest.TestCase):
    """A made-up job on real git repos, judged by the real gate, watched once a simulated minute."""
    LINE = "factory/popcorn-line"
    put = FactsTest.put

    def setUp(self):
        gate = os.environ.get("POPCORN_GATE_PY")
        if not gate:
            self.skipTest("POPCORN_GATE_PY is unset; the real gate integration needs gate.py")
        self.gate_path = Path(gate)
        self.gate = load_gate(self.gate_path)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.repo, origin, self.state = root / "checkout", root / "origin.git", root / "state"
        self.state.mkdir()
        subprocess.run(["git", "init", "-q", "-b", self.LINE, str(self.repo)], check=True)
        subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
        git(self.repo, "remote", "add", "origin", str(origin))
        git(self.repo, "config", "user.email", "k@test")
        git(self.repo, "config", "user.name", "k")
        tasks = [{"id": i, "needs": n, "files": [i + "/"], "done": "/usr/bin/true"} for i, n in PLAN]
        self.put({"factory/tasks.json": json.dumps({"tasks": tasks})}, self.LINE)
        self.now, self.pushes = T0, 0
        self.sent, self.sent_times, self.looks, self.printed = [], [], [], []
        self.deliver_exit, self.box_exit, self.reply_exit, self.answers = 0, 0, 0, True
        self.args = argparse.Namespace(repo=self.repo, line=self.LINE, send=True, watch=False, run_gate=None, loop=60)
        real = subprocess.run

        def run(command, **kwargs):
            if len(command) > 2 and Path(str(command[1])).name == "slack_window.py":
                return self.slack(command)
            return real(command, **kwargs)

        self.enterContext(patch.object(keeper.subprocess, "run", run))
        self.enterContext(patch.object(keeper, "boot_id", lambda: "boot"))
        self.enterContext(patch.object(keeper, "DOT_LOCK", root / "dot.lock"))
        self.enterContext(patch.object(keeper, "time", argparse.Namespace(monotonic=lambda: self.now)))
        self.enterContext(patch("builtins.print", lambda *a, **k: self.printed.append(a[0])))
        self.tick()  # first pass records the plan

    def slack(self, command):
        verb, code, out = command[2], 0, ""
        if verb == "deliver":
            text = Path(command[3]).read_text().strip()
            code = self.deliver_exit
            out = {"pressed": True, "at": self.now} if code == 0 else {"unseen_at": self.now} if code == 6 else "refused: x"
            if code in (0, 6):
                self.sent.append(text)
                self.sent_times.append(self.now)
        elif verb == "box":
            self.looks.append("box")
            code = self.box_exit
            if code == "timeout":
                raise subprocess.TimeoutExpired(command, keeper.READ_TIMEOUT)
        else:
            self.looks.append("reply")
            code = self.reply_exit
            after = float(command[4])
            out = {"ts": str(int(after) + 30), "text": "KEEPER ok"} if self.answers else {"reply": None}
        return subprocess.CompletedProcess(command, code, out if isinstance(out, str) else json.dumps(out), "")

    def tick(self):
        return keeper.tick(self.args, self.state)

    def run_for(self, minutes):
        return [(self.advance(), self.tick())[1] for _ in range(minutes)]

    def advance(self):
        self.now += MIN

    def push(self, task, good=True):
        self.pushes += 1
        path = f"{task}/{self.pushes}.txt" if good else f"outside-{self.pushes}.txt"
        base = "origin/" + self.LINE
        self.put({path: str(self.pushes)}, "dot/" + task, base)

    def judge(self, task, good=True):
        self.push(task, good)
        self.gate.poll(str(self.repo), self.LINE)

    def named(self):
        return [re.search(r": ([a-z, ]*)\. ", text).group(1) for text in self.sent]

    def ledger(self):
        return [json.loads(line) for line in (self.state / "ledger.jsonl").read_text().splitlines()]

    def log(self):
        path = self.state / "keeper-log.jsonl"
        return path.read_text() if path.exists() else ""


class HalfWayStallTest(Job):
    def test_only_the_ready_tasks_with_no_push_are_named_once_and_a_resumed_job_is_left_alone(self):
        self.judge("a")
        self.push("e")  # pushed, not judged
        self.run_for(9)
        self.assertEqual(self.sent, [])
        self.run_for(3)
        self.assertEqual(self.named(), ["b, c"])  # not a (passed), d (waiting) or e (unjudged)
        for task in ("b", "c", "d", "e"):
            self.run_for(5)
            self.judge(task)
        self.run_for(90)
        self.assertEqual(self.named(), ["b, c"])

    def test_a_second_stall_later_in_the_job_gets_its_own_reminder(self):
        self.judge("a")
        self.run_for(25)
        self.judge("b")
        self.run_for(45)
        self.assertEqual(self.named(), ["b, c, e", "c, e"])
        gap = self.sent_times[1] - self.sent_times[0]
        self.assertGreaterEqual(gap, keeper.COOLDOWN)

    def test_a_refused_task_left_alone_half_way_is_named(self):
        self.judge("a")
        self.judge("b", good=False)
        self.run_for(35)
        self.assertEqual(self.named(), ["c, e", "b"])  # the ready ones first, then the refused one
        self.assertIn("REFUSED verdict", self.sent[1])

    def test_a_parked_task_does_not_blind_the_keeper_to_the_rest_of_the_job(self):
        self.judge("a")
        self.judge("b", good=False)
        self.judge("b", good=False)  # the gate writes PARKED
        verdict = json.loads(git(self.repo, "show", f"origin/{self.LINE}:factory/verdicts/b.json"))
        self.assertEqual(verdict["verdict"], "PARKED")
        entries = self.run_for(25)
        self.assertEqual(self.named(), ["c, e"])
        self.assertNotIn("bad_facts", entries[-1])
        self.assertIn("b", entries[-1]["needs_a_person"])

    def test_while_another_agent_pushes_the_stalled_task_is_named_after_the_line_goes_quiet(self):
        self.judge("a")
        for _ in range(8):  # e is being worked on for 40 minutes; b and c are not
            self.push("e")
            self.run_for(5)
        self.assertEqual(self.sent, [])
        self.run_for(12)
        self.assertEqual(self.named(), ["b, c"])


class BusyBoxTest(Job):
    def stall(self):
        self.judge("a")
        self.deliver_exit = self.box_exit = 3
        self.run_for(60)

    def test_a_busy_box_is_reported_once_and_uses_up_no_limit(self):
        self.stall()
        self.assertEqual(self.sent, [])
        self.assertEqual([e["status"] for e in self.ledger()].count("BUSY"), 1)
        self.assertEqual(self.log().count("holds words"), 1)
        self.assertEqual(sum("holds words" in line for line in self.printed), 1)
        self.assertEqual(keeper.read_attempts(self.state / "ledger.jsonl"), [])
        self.assertGreater(self.looks.count("box"), 10)
        self.assertNotIn("DOT_UNREACHED", self.log())

    def test_the_reminder_goes_out_when_the_box_empties_and_the_job_is_still_stalled(self):
        self.stall()
        self.deliver_exit = self.box_exit = 0
        self.run_for(2)
        self.assertEqual(self.named(), ["b, c, e"])

    def test_no_reminder_if_the_job_moved_while_the_box_was_busy(self):
        self.stall()
        for task in ("b", "c", "e", "d"):
            self.judge(task)
        self.deliver_exit = self.box_exit = 0
        self.run_for(60)
        self.assertEqual(self.sent, [])

    def test_a_box_that_cannot_be_read_is_reported_once_and_looked_at_again(self):
        for unreadable in ("timeout", 1):
            with self.subTest(unreadable=unreadable):
                self.setUp()
                self.judge("a")
                self.deliver_exit = self.box_exit = 3
                self.run_for(15)
                self.box_exit, self.deliver_exit = unreadable, 0
                self.run_for(15)
                self.assertNotIn("could not be read", self.log())
                looked = len(self.looks)
                self.run_for(60)
                self.assertEqual(self.sent, [])
                self.assertEqual(self.log().count("could not be read"), 1)
                self.assertEqual(sum("could not be read" in line for line in self.printed), 1)
                self.assertEqual(self.log().count("holds words"), 1)
                self.assertGreater(len(self.looks), looked + 30)
                self.box_exit = 0
                self.run_for(1)
                self.assertEqual(self.named(), ["b, c, e"])

    def test_a_crash_while_reporting_the_busy_box_does_not_lose_the_report(self):
        self.judge("a")
        self.deliver_exit = self.box_exit = 3
        log, crashed = keeper._log, []

        def crash(state, entry):
            if entry.get("result") == keeper.BOX_BUSY and not crashed:
                crashed.append(True)
                raise SystemExit(143)
            log(state, entry)

        with patch.object(keeper, "_log", crash), self.assertRaises(SystemExit):
            self.run_for(60)
        self.run_for(30)
        self.assertEqual(self.log().count("holds words"), 1)

    def test_a_crash_between_the_busy_ledger_line_and_the_flag_reports_once(self):
        self.judge("a")
        self.deliver_exit = self.box_exit = 3
        save, crashed = keeper.save_json, []

        def crash(path, data):
            if data.get("box_busy") and not crashed:
                crashed.append(True)
                raise SystemExit(143)
            save(path, data)

        with patch.object(keeper, "save_json", crash), self.assertRaises(SystemExit):
            self.run_for(60)
        before = self.log().count("holds words")
        self.run_for(30)
        self.assertLessEqual(self.log().count("holds words"), before + 1)
        self.assertGreaterEqual(self.log().count("holds words"), 1)

    def test_the_next_busy_spell_is_reported_again(self):
        self.stall()
        self.deliver_exit = self.box_exit = 0
        self.run_for(2)
        self.judge("b")
        self.deliver_exit = self.box_exit = 3
        self.run_for(60)
        self.assertEqual(self.log().count("holds words"), 2)


class UnclearSendTest(Job):
    def stall(self, minutes):
        self.judge("a")
        self.run_for(minutes)

    def test_an_unseen_press_is_never_repeated_and_is_reported_once(self):
        self.deliver_exit, self.reply_exit = 6, 6
        self.stall(200)
        self.assertEqual(self.named(), ["b, c, e"])
        self.assertEqual(self.log().count("SEND UNCLEAR"), 1)
        self.assertEqual(sum("SEND UNCLEAR" in line for line in self.printed), 1)
        looks = len(self.looks)
        self.assertGreater(looks, 5)  # it did look again, reading only
        self.run_for(30)
        self.assertEqual(len(self.looks), looks)

    def test_a_later_look_that_finds_dots_answer_settles_it(self):
        self.deliver_exit, self.reply_exit = 6, 6
        self.stall(24)
        self.reply_exit = 0
        self.run_for(1)
        last = keeper.read_attempts(self.state / "ledger.jsonl")[-1]
        self.assertEqual((last["status"], last["unclear"]), ("ARRIVED", False))
        self.assertNotIn("SEND UNCLEAR", self.log())

    def test_real_progress_settles_it_and_the_next_stall_is_reminded(self):
        self.deliver_exit, self.reply_exit = 6, 6
        self.stall(25)
        self.judge("b")
        self.deliver_exit, self.reply_exit = 0, 0
        self.run_for(45)
        self.assertEqual(self.named(), ["b, c, e", "c, e"])

    def test_a_press_seen_whose_reply_cannot_be_read_is_not_repeated(self):
        self.reply_exit = 1
        self.stall(200)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("b", self.tick()["needs_a_person"])

    def test_a_timed_out_sender_may_have_pressed_so_it_is_not_repeated(self):
        def hung(command):
            self.sent.append("x")
            raise subprocess.TimeoutExpired(command, 360)
        with patch.object(self, "slack", hung):
            self.stall(200)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.log().count("SEND UNCLEAR"), 1)

    def test_a_keeper_killed_during_the_send_does_not_send_again(self):
        def killed(command):
            self.sent.append("x")
            raise SystemExit(143)
        with patch.object(self, "slack", killed):
            with self.assertRaises(SystemExit):
                self.stall(200)
        self.run_for(200)
        self.assertEqual(len(self.sent), 1)


class StallLimitTest(Job):
    """A part that needs another is late after 10 minutes, a first part after 20, a row may name its own."""
    def plan(self, **wait):
        """first: no needs. later: needs done. done is passed before the clock starts."""
        rows = [{"id": "done", "needs": []}, {"id": "first", "needs": []}, {"id": "later", "needs": ["done"]}]
        for row in rows:
            row.update(files=[row["id"] + "/"], done="/usr/bin/true")
            if row["id"] in wait:
                row["ready_wait_minutes"] = wait[row["id"]]
        self.put({"factory/tasks.json": json.dumps({"tasks": rows})}, self.LINE, "origin/" + self.LINE)
        self.judge("done")
        self.tick()  # the minute the keeper first sees "done" passed

    def reminded_after(self, minutes=60):
        """id -> minutes from ready to the first reminder that names it."""
        start, seen = self.now, {}
        for _ in range(minutes):
            self.run_for(1)
            for text in self.named():
                for task in text.split(", "):
                    seen.setdefault(task, (self.now - start) // MIN)
        return seen

    def test_a_later_part_is_late_after_ten_minutes_not_nine(self):
        self.put({"factory/tasks.json": json.dumps({"tasks": [
            {"id": "done", "files": ["done/"], "done": "/usr/bin/true"},
            {"id": "later", "needs": ["done"], "files": ["later/"], "done": "/usr/bin/true"}]})},
            self.LINE, "origin/" + self.LINE)
        self.judge("done")
        self.tick()
        self.run_for(9)
        self.assertEqual(self.sent, [])
        self.run_for(2)
        self.assertEqual(self.named(), ["later"])

    def test_a_first_part_keeps_twenty_minutes(self):
        self.put({"factory/tasks.json": json.dumps({"tasks": [
            {"id": "first", "files": ["first/"], "done": "/usr/bin/true"}]})}, self.LINE, "origin/" + self.LINE)
        self.tick()
        self.run_for(11)
        self.assertEqual(self.sent, [])
        self.run_for(8)
        self.assertEqual(self.sent, [])
        self.run_for(2)
        self.assertEqual(self.named(), ["first"])

    def test_one_reminder_per_stall(self):
        self.plan()
        self.run_for(120)
        self.assertEqual(self.named(), ["later"])
        self.assertIn("later", self.tick()["needs_a_person"])  # still stuck: a person is flagged, Dot is not nagged

    def test_an_unanswered_reminder_is_not_repeated_either(self):
        self.plan()
        self.answers = False
        self.run_for(120)
        self.assertEqual(self.named(), ["later"])

    def test_a_row_may_name_its_own_wait(self):
        self.plan(first=5, later=45)
        seen = self.reminded_after(30)
        self.assertEqual(sorted(seen), ["first"])
        self.assertLessEqual(seen["first"], 11)  # its own 5 minutes, held by the 10 quiet minutes

    def test_a_long_row_wait_holds(self):
        self.plan(later=45)
        self.assertEqual(self.reminded_after(44), {"first": 21})

    def test_a_bad_row_wait_is_ignored_and_reported_once(self):
        for bad in (True, 0, 241, 7.5, "15", None):
            with self.subTest(bad=bad):
                self.setUp()
                self.plan(later=bad)
                entries = self.run_for(14)
                self.assertEqual(self.named(), ["later"])
                self.assertNotIn("bad_facts", entries[-1])
                self.assertEqual(self.log().count("bad_ready_wait"), 1)

    def test_the_gate_and_the_row_adder_accept_the_extra_field(self):
        adder = ADDER if ADDER.is_file() else self.gate_path.with_name(ADDER.name)
        if not adder.is_file():
            self.skipTest("add_task_rows.py is required beside this test or the supplied gate.py")
        rows = self.state / "rows.json"
        plan = self.state / "tasks.json"
        rows.write_text(json.dumps([{"id": "new", "needs": [], "files": ["new/"], "done": "/usr/bin/true",
                                     "ready_wait_minutes": 30}]))
        plan.write_text(json.dumps({"tasks": []}))
        subprocess.run([sys.executable, "-I", "-B", str(adder), str(plan), str(rows)], check=True, capture_output=True)
        self.assertEqual(json.loads(plan.read_text())["tasks"][0]["ready_wait_minutes"], 30)
        self.put({"factory/tasks.json": plan.read_text()}, self.LINE, "origin/" + self.LINE)
        self.judge("new")
        verdict = git(self.repo, "show", f"origin/{self.LINE}:factory/verdicts/new.json")
        self.assertEqual(json.loads(verdict)["verdict"], "PASSED")


class MissingGateTest(unittest.TestCase):
    def test_an_unset_gate_skips_the_integration_cases_with_a_reason(self):
        with patch.dict(os.environ):
            os.environ.pop("POPCORN_GATE_PY", None)
            for case in (HalfWayStallTest, BusyBoxTest, UnclearSendTest, StallLimitTest):
                with self.subTest(case=case.__name__):
                    result = unittest.TestResult()
                    case(unittest.TestLoader().getTestCaseNames(case)[0]).run(result)
                    self.assertEqual(result.errors, [])
                    self.assertEqual(len(result.skipped), 1)
                    self.assertIn("POPCORN_GATE_PY is unset", result.skipped[0][1])


class StartupTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.state = Path(tmp) / "state"
        self.settings_file = Path(tmp) / "settings.json"
        self.lock = Path(tmp) / "send-lock"
        self.settings = {"sender_name": "Example Sender", "dot_name": "example-helper", "lock_dir": str(self.lock)}
        env = self.enterContext(patch.dict(os.environ))
        env.pop("POPCORN_HELPER_SETTINGS", None)

    def start(self, *extra):
        out = io.StringIO()
        argv = ["keeper.py", "--repo", "unused", "--state", str(self.state), "--send", *extra]
        with (patch.object(sys, "argv", argv), patch.object(keeper.signal, "signal"),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(out)):
            try:
                code = keeper.main()
            except SystemExit as exc:
                code = exc.code
        return code or 0, out.getvalue().splitlines()

    def test_missing_settings_stops_before_creating_state_or_running_a_pass(self):
        for extra in ((), ("--settings",), ("--settings", str(self.settings_file))):
            with self.subTest(extra=extra), patch.object(keeper, "tick", return_value={}) as tick:
                code, lines = self.start(*extra)
                self.assertNotEqual(code, 0)
                self.assertEqual(len(lines), 1)
                self.assertIn("POPCORN_HELPER_SETTINGS", lines[0])
                self.assertFalse(self.state.exists())
                tick.assert_not_called()

    def test_gate_after_accepts_nonnegative_integers_and_requires_run_gate(self):
        self.settings_file.write_text(json.dumps(self.settings))
        settings = ("--settings", str(self.settings_file))
        with (patch.object(keeper, "DOT_LOCK"), patch.object(keeper, "tick", return_value={}) as tick):
            for extra in (("--gate-after", "0"), ("--run-gate", "gate.py", "--gate-after", "-1"),
                          ("--run-gate", "gate.py", "--gate-after", "1.5")):
                with self.subTest(extra=extra):
                    code, lines = self.start(*settings, *extra)
                    self.assertEqual(code, 2)
                    self.assertIn("--gate-after", lines[-1])
                    tick.assert_not_called()
            for seconds in (0, 10):
                self.assertEqual(self.start(*settings, "--run-gate", "gate.py", "--gate-after", str(seconds)), (0, []))
                self.assertEqual(tick.call_args.args[0].gate_after, seconds)

    def test_incomplete_settings_name_the_key_and_do_not_run_a_pass(self):
        self.enterContext(patch.object(keeper, "DOT_LOCK"))
        for key, original in self.settings.items():
            invalid = (None, "", " ", 7, " " + original, original + " ")
            if key == "lock_dir":
                invalid += ("example/send-lock", "~/example/send-lock")
            for index, value in enumerate(invalid):
                with self.subTest(key=key, value=value), patch.object(keeper, "tick") as tick:
                    self.state = self.settings_file.parent / f"state-{key}-{index}"
                    settings = dict(self.settings)
                    if value is None:
                        del settings[key]
                    else:
                        settings[key] = value
                    self.settings_file.write_text(json.dumps(settings))
                    code, lines = self.start("--settings", str(self.settings_file))
                    self.assertNotEqual(code, 0)
                    self.assertEqual(len(lines), 1)
                    self.assertIn(key, lines[0])
                    self.assertFalse(self.state.exists())
                    tick.assert_not_called()

    def test_settings_reach_the_sender_and_select_the_lock(self):
        self.settings_file.write_text(json.dumps(self.settings))

        def send(command, **kwargs):
            self.assertTrue(self.lock.is_dir())
            self.assertEqual(command[2], "deliver")
            env = kwargs.get("env", os.environ)
            self.assertEqual(Path(env["POPCORN_HELPER_SETTINGS"]), self.settings_file)
            return subprocess.CompletedProcess(command, 0, '{"pressed": true, "at": 123}', "")

        for extra in (("--settings", str(self.settings_file)), ()):
            with (self.subTest(extra=extra), patch.dict(os.environ),
                  patch.object(keeper, "DOT_LOCK", self.state / "unused" / "lock")):
                os.environ["POPCORN_HELPER_SETTINGS"] = str(self.settings_file) if not extra else "unused"
                with (patch.object(keeper.subprocess, "run", side_effect=send) as run,
                      patch.object(keeper, "tick", side_effect=lambda args, state: keeper.send_to_dot("test", state))):
                    self.assertEqual(self.start(*extra), (0, []))
                run.assert_called_once()
                self.assertFalse(self.lock.exists())


class WaitForPersonTest(unittest.TestCase):
    AT = "2026-12-25T12:00:00+00:00"

    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.state / "keeper-log.jsonl"
        self.ledger = self.state / "ledger.jsonl"
        self.now = T0 + 40 * MIN
        self.elapsed = 0
        self.on_sleep = lambda: None

    def append(self, **entry):
        with self.log.open("a") as log:
            log.write(json.dumps({"at": self.AT, **entry}) + "\n")

    @contextlib.contextmanager
    def fake_keeper(self, snapshot):
        def read_facts(repo, line, memory, now):
            memory.setdefault("started_at", T0)
            return {**snapshot, "now": self.now, "fetched_at": self.now}

        with (patch.object(keeper, "boot_id", return_value="boot"),
              patch.object(keeper, "read_facts", side_effect=read_facts),
              patch.object(keeper.time, "monotonic", lambda: self.now),
              patch.object(keeper.subprocess, "run", side_effect=AssertionError("unexpected process")),
              contextlib.redirect_stdout(io.StringIO())):
            yield

    def write_pass(self, snapshot, send=None):
        args = argparse.Namespace(repo="unused", line="line", send=send is not None, run_gate=None, loop=0)
        with self.fake_keeper(snapshot):
            return keeper._tick(args, self.state, send)

    def alert(self, *expected):
        code, lines = self.wait()
        self.assertEqual(code, 3)
        self.assertEqual(len(lines), 1)
        at, labels = lines[0].split(" needs a person: ")
        self.assertIn(at, [json.loads(line)["at"] for line in self.log.read_bytes().split(b"\n")[:-1]])
        self.assertEqual(labels, ", ".join(expected))

    def wait(self):
        def sleep(seconds):
            self.elapsed += seconds
            self.assertLessEqual(self.elapsed, 31 * MIN)
            self.on_sleep()

        argv = ["keeper.py", "--wait-for-person", "--state", str(self.state)]
        out = io.StringIO()
        with (patch.object(sys, "argv", argv), patch.object(keeper.signal, "signal"),
              patch.object(keeper, "tick") as tick, patch.object(keeper.subprocess, "run") as run,
              patch.object(keeper.time, "monotonic", lambda: self.elapsed),
              patch.object(keeper.time, "sleep", sleep), patch.dict(os.environ),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(out)):
            os.environ.pop("POPCORN_HELPER_SETTINGS", None)
            try:
                code = keeper.main()
            except SystemExit as exc:
                code = exc.code
        tick.assert_not_called()
        run.assert_not_called()
        return code or 0, out.getvalue().splitlines()

    def test_quiet_line_and_unterminated_completion_leave_the_call_open(self):
        self.write_pass(facts())
        self.assertEqual(self.write_pass(facts("parked", "parked"))["needs_a_person"], ["a", "b"])
        self.assertTrue(self.write_pass(facts("unjudged", "unjudged"))["quiet"])
        self.write_pass(facts("passed", "passed", "passed"))
        self.log.write_bytes(self.log.read_bytes()[:-1])
        original = self.log.read_bytes()
        files = set(self.state.iterdir())
        self.alert("a", "b")
        self.assertEqual(self.log.read_bytes(), original)
        self.assertEqual(set(self.state.iterdir()), files)

    def test_each_progress_count_closes_an_old_call(self):
        smaller = facts("unjudged", "unjudged")
        smaller["tasks"].pop()
        del smaller["status"]["c"]
        for snapshot in (facts("passed", "unjudged"), facts("refused", "unjudged"), smaller):
            with self.subTest(status=snapshot["status"]):
                self.log.unlink(missing_ok=True)
                self.elapsed = 0
                self.write_pass(facts("parked", "unjudged"))
                self.assertEqual(self.write_pass(facts("parked", "unjudged"))["needs_a_person"], ["a"])
                self.assertEqual(self.write_pass(snapshot)["needs_a_person"], [])
                self.assertEqual(self.wait()[0], 4)

    def test_zero_tasks_does_not_pass_but_later_all_passed_does(self):
        self.write_pass(facts())
        self.write_pass(facts("parked", "unjudged"))
        self.write_pass({**facts(), "tasks": [], "status": {}})
        self.on_sleep = lambda: self.write_pass(facts("passed", "passed", "passed")) if self.elapsed == 1 else None
        self.assertEqual(self.wait(), (0, []))
        self.assertGreater(self.elapsed, 0)

    def test_run_cap_calls_for_a_person(self):
        snapshot = facts("unjudged", "unjudged", strays=["stray:tip"])
        self.write_pass(snapshot)
        for index in range(keeper.MAX_PER_RUN):
            keeper.append_ledger(self.ledger, said("OFF_PLAN", T0 + index, arrived_at=T0 + index))
        entry = self.write_pass(snapshot)
        self.assertEqual(entry["out_of_messages"], ["OFF_PLAN"])
        self.assertEqual(entry["needs_a_person"], [])
        self.alert("OFF_PLAN")

    def test_sender_stop_calls_for_a_person_even_on_the_first_pass(self):
        (self.state / "sender-stopped").write_text("check the window")
        self.assertIn("sender_stopped", self.write_pass(facts()))
        self.alert("sender_stopped")

    def test_finished_parked_job_is_reported_after_its_log_goes_stale(self):
        snapshot = facts("parked", "passed")
        argv = ["keeper.py", "--repo", "unused", "--state", str(self.state), "--loop", "60",
                "--settings", write_settings(self.state)]

        def sleep(seconds):
            self.now += seconds
            self.assertLess(self.now, T0 + 100 * MIN)

        with (self.fake_keeper(snapshot), patch.object(sys, "argv", argv),
              patch.object(keeper.signal, "signal"), patch.object(keeper, "DOT_LOCK"),
              patch.object(keeper.time, "sleep", sleep), patch.dict(os.environ)):
            keeper.main()
        last_line = self.log.read_bytes().splitlines(keepends=True)[-1]
        self.assertEqual(json.loads(last_line)["parked"], ["a"])
        self.log.write_bytes(last_line)
        os.utime(self.log, (T0, T0))
        self.alert("a")
        self.assertEqual(self.elapsed, 0)

    def test_unreadable_box_call_survives_the_next_line_in_the_same_pass(self):
        snapshot = facts("unjudged", "unjudged", strays=["stray:tip"])
        self.write_pass(snapshot)
        self.write_pass(snapshot, lambda *_: {"result": keeper.BOX_BUSY, "busy": True})
        send = self.fail
        with patch.object(keeper, "look_at_box", return_value="unread"):
            self.write_pass(snapshot, send)
            self.now += keeper.BOX_UNREAD_WAIT
            self.assertEqual(self.write_pass(snapshot, send)["needs_a_person"], [])
        self.alert(keeper.BOX_UNREAD)

    def test_later_arrival_closes_only_the_unclear_send(self):
        snapshot = facts("parked", "unjudged", strays=["stray:tip"])
        self.write_pass(snapshot)
        self.write_pass(snapshot, lambda *_: {"result": "send unclear", "unclear": True})
        self.now += keeper.UNCLEAR_WAIT
        send = self.fail
        self.assertEqual(self.write_pass(snapshot, send)["needs_a_person"], ["a"])
        self.alert("a", "SEND UNCLEAR")
        keeper.append_ledger(self.ledger, dict(rule="OFF_PLAN", at=self.now, status="UNKNOWN", pending=True))

        def arrived(attempt, now, *_):
            return {**attempt, "status": "ARRIVED", "pending": False, "arrived_at": now}

        snapshot = facts("unjudged", "unjudged")
        with patch.object(keeper, "check_reply", side_effect=arrived):
            self.write_pass(snapshot, send)
        self.assertIn('"arrival": "ARRIVED"', self.log.read_text())
        self.alert("a")

    def test_missing_lock_and_log_time_out_without_creating_state(self):
        self.state /= "absent"
        self.log = self.state / self.log.name
        code, lines = self.wait()
        self.assertEqual((code, self.elapsed), (4, 900))
        self.assertEqual(lines, ["keeper has shown no sign of life for 15 minutes"])
        self.assertFalse(self.state.exists())

    def test_quiet_log_stays_healthy_until_fifteen_minutes_after_the_last_pass(self):
        lock = self.state / "keeper.lock"
        self.append(passed=0, tasks=2)
        original_log = self.log.read_bytes()

        def pass_if_due():
            if self.elapsed in (300, 600, 960):
                lock.write_bytes(b"")
                # The pass began two seconds before the watch saw the new mtime.
                stamp = T0 + self.elapsed - 2
                os.utime(lock, (stamp, stamp))

        self.on_sleep = pass_if_due
        with patch.object(keeper.time, "time", lambda: T0 + self.elapsed):
            code, lines = self.wait()
        self.assertEqual((code, self.elapsed), (4, 1858))
        self.assertEqual(lines, ["keeper has shown no sign of life for 15 minutes"])
        self.assertEqual(self.log.read_bytes(), original_log)
        self.assertEqual(lock.stat().st_mtime, T0 + 958)

    def test_each_changed_future_lock_time_counts_once(self):
        lock = self.state / "keeper.lock"
        lock.touch()
        os.utime(lock, (T0 + 3600, T0 + 3600))

        def pass_if_due():
            if self.elapsed == 600:
                os.utime(lock, (T0 + 7200, T0 + 7200))

        self.on_sleep = pass_if_due
        with patch.object(keeper.time, "time", lambda: T0 + self.elapsed):
            code, lines = self.wait()
        self.assertEqual((code, self.elapsed), (4, 1500))
        self.assertEqual(lines, ["keeper has shown no sign of life for 15 minutes"])

    def test_growth_restarts_the_fifteen_minute_wait_even_for_a_partial_line(self):
        self.append(passed=0, tasks=2)

        def grow():
            if self.elapsed == 600:
                with self.log.open("a") as log:
                    log.write('{"at":')

        self.on_sleep = grow
        code, lines = self.wait()
        self.assertEqual((code, self.elapsed), (4, 1500))
        self.assertEqual(len(lines), 1)

    def test_stale_log_and_lock_time_out_fifteen_minutes_after_watch_starts(self):
        self.append(passed=0, tasks=2)
        os.utime(self.log, (T0, T0))
        lock = self.state / "keeper.lock"
        lock.touch()
        os.utime(lock, (T0, T0))
        with patch.object(keeper.time, "time", lambda: T0 + 900):
            code, lines = self.wait()
        self.assertEqual((code, self.elapsed), (4, 900))
        self.assertEqual(lines, ["keeper has shown no sign of life for 15 minutes"])


class ArrivalRulesTest(unittest.TestCase):
    def test_dot_idle_requires_an_arrival_and_no_push_since_it(self):
        attempt = dict(rule="OFF_PLAN", at=T0 + 21 * MIN, arrived_at=T0 + 22 * MIN, status="ARRIVED")
        now = T0 + 50 * MIN
        result = keeper.decide(facts(), now, [attempt], last_arrived=attempt["arrived_at"], last_attempt=attempt)
        self.assertEqual(result[0], "DOT_IDLE")
        self.assertIsNone(keeper.decide(facts(), T0 + 41 * MIN, [attempt],
                                        last_arrived=attempt["arrived_at"], last_attempt=attempt))
        pushed = {**facts(), "last_push": T0 + 30 * MIN}
        result = keeper.decide(pushed, now, [attempt], last_arrived=attempt["arrived_at"], last_attempt=attempt)
        self.assertEqual(result[0], "READY_IDLE")

    def test_failed_and_unknown_nudges_spend_the_nudge_cap(self):
        attempts = [dict(rule="READY_IDLE", at=T0 + (21 + i * 21) * MIN, status=status)
                    for i, status in enumerate(("NOT ARRIVED", "UNKNOWN", "NOT ARRIVED"))]
        self.assertIsNone(keeper.decide(facts(), T0 + 200 * MIN, attempts))


if __name__ == "__main__":
    unittest.main()
