"""Stand-in door and stand-in bot, made-up jobs. Each test reads the calls they received."""
import json, signal, subprocess, sys, tempfile, time, unittest
from pathlib import Path

import popcorn_runner as R

DOOR = '''
import json, re, sys
from pathlib import Path
home = Path(sys.argv[1]); args = sys.argv[2:]
world = json.loads((home / "world.json").read_text())
(home / "calls.log").open("a").write("door " + " ".join(args) + "\\n")
if args[0] == "wait":
    print(world["wait"].pop(0) if world["wait"] else "Still waiting")
    (home / "world.json").write_text(json.dumps(world)); sys.exit()
if args[0] == "stop":
    how = world.get("stop", "ok")
    if how == "busy": world["stop"] = "ok"; print("Popcorn door is busy")
    elif how == "fail": print("a door program did not stop; its identity is still recorded")
    else:
        job = args[2]
        world["jobs"][job] = [line.replace(" alive", " ended") for line in world["jobs"][job]]
        world["running"] = [name for name in world["running"] if name != job]
        print("STOPPED " + job)
    (home / "world.json").write_text(json.dumps(world)); sys.exit(0 if how == "ok" else 2)
if args[0] == "check":
    print("PLAN OK" if (home / "plans" / args[2] / "good").exists() else "SPEC.md is thin"); sys.exit(0 if (home / "plans" / args[2] / "good").exists() else 2)
assert args == ["status"]
print("Running job " + (", ".join(world["running"]) or "none"))
for job, lines in sorted(world["jobs"].items()):
    for line in lines: print(job, line)
queue = home / "plans/QUEUE.txt"
names = [n for n in queue.read_text().split("\\n") if n.strip()] if queue.exists() else []
if any(not re.fullmatch(r"[a-z]+(-[a-z]+){1,5}", n) for n in names): print("QUEUE fault: invalid job name")
elif names: print("Queue " + ", ".join(names))
'''

BOT = '''
import json, os, re, sys, time
from pathlib import Path
home = Path(os.environ["STAND_HOME"])
argv = sys.argv[1:]
if "PLANNING turn" in argv[1]:
    (home / "calls.log").open("a").write("planner x\\n")
    (home / "prompts.log").open("a").write(json.dumps(argv[1]) + "\\n")
    (home / "argv.json").write_text(json.dumps({"argv": argv, "planning": os.environ.get("POPCORN_PLANNING")}))
    exec((home / "planner.py").read_text()); sys.exit()
job = re.search(r"job ([a-z-]+) through", argv[1])[1]
(home / "calls.log").open("a").write("bot " + job + "\\n")
(home / "prompts.log").open("a").write(json.dumps(argv[1]) + "\\n")
(home / "argv.json").write_text(json.dumps({"argv": argv, "key": os.environ.get("DOOR_KEY")}))
world = json.loads((home / "world.json").read_text())
how = world.get("bot", {}).get(job, "done")
if "joins" in world:
    world["running"] = [world.pop("joins")]
    (home / "world.json").write_text(json.dumps(world))
if how == "sleep": time.sleep(60)
if how == "done":
    world["jobs"][job] = ["last result DONE"]
    (home / "world.json").write_text(json.dumps(world)); print("RUNNER: MORE")
elif how == "nothing": print("RUNNER: MORE")
elif how == "crash": sys.exit(1)
else: print(how)
'''

JOBS = ["job-one", "job-two", "job-three"]


class Stand(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        (self.home / "door.py").write_text(DOOR)
        bot = self.home / "claude"; bot.write_text(f"#!{sys.executable}\n" + BOT); bot.chmod(0o755)
        door = self.home / "door.sh"
        door.write_text(f'#!/bin/sh\nexport DOOR_KEY=from-door-sh STAND_HOME="{self.home}"\n'
                        f'exec "{sys.executable}" "{self.home}/door.py" "{self.home}" "$@"\n')
        door.chmod(0o755)
        (self.home / "etc").mkdir()
        for job in JOBS:
            self.plan(job)
        self.queue(*JOBS)
        self.world(jobs={job: ["last result ASSEMBLY PASSED current"] for job in JOBS})
        self.cfg = R.Config(home=self.home, state=self.home / "runner", etc=self.home / "etc",
                            name="stand", claude=str(bot), python=sys.executable)
        self.cfg.state.mkdir()
        self.cfg.pause_seconds = 0

    def plan(self, job, published=True):
        (self.home / "plans" / job / "tests").mkdir(parents=True, exist_ok=True)
        for name in ("SPEC.md", "tasks.json", "tests/test_a.py"):
            (self.home / "plans" / job / name).write_text("x")
        (self.home / "state" / job).mkdir(parents=True, exist_ok=True)
        (self.home / "state" / job / "job.json").write_text(json.dumps({"published": {}} if published else {}))

    def queue(self, *jobs):
        (self.home / "plans").mkdir(exist_ok=True)
        (self.home / "plans/QUEUE.txt").write_text("".join(j + "\n" for j in jobs))

    def world(self, **change):
        path = self.home / "world.json"
        world = json.loads(path.read_text()) if path.exists() else {"running": [], "jobs": {}, "wait": [], "bot": {}}
        world.update(change); path.write_text(json.dumps(world))

    def calls(self, kind="bot"):
        log = self.home / "calls.log"
        return [l.split(" ", 1)[1] for l in log.read_text().splitlines() if l.startswith(kind)] if log.exists() else []

    def prompts(self):
        return [json.loads(l) for l in (self.home / "prompts.log").read_text().splitlines()]

    def ticks(self, n):
        for _ in range(n):
            R.tick(self.cfg)

    def log(self):
        return (self.cfg.state / "runner.log").read_text()


class Runner(Stand):
    # C1
    def test_next_starts_by_itself_in_order_and_stops_at_the_end(self):
        self.ticks(8)
        self.assertEqual(self.calls(), JOBS)

    def test_repair_job_done_counts_for_the_base(self):
        self.world(jobs={"job-one": ["last result REVIEW FIX FIRST abc"], "job-one-fix": ["last result DONE"]})
        self.ticks(1)
        self.assertEqual(self.calls(), ["job-two"])

    def test_unfinished_job_keeps_the_next_one_out(self):
        self.world(bot={"job-one": "nothing"}); self.ticks(10)
        self.assertEqual(set(self.calls()), {"job-one"})

    # C2
    def test_other_unfinished_running_job_blocks(self):
        self.world(running=["job-three"]); self.ticks(3)
        self.assertEqual(self.calls(), [])

    def test_finished_job_with_live_helpers_is_stopped_once_then_the_next_starts(self):
        self.world(running=["job-one"], jobs={"job-one": ["keeper alive", "line_guard alive", "last result DONE"]})
        self.ticks(1)
        self.assertEqual((self.calls(), self.calls("door").count("stop --job job-one")), ([], 1))
        self.ticks(1)
        self.assertEqual((self.calls(), self.calls("door").count("stop --job job-one")), (["job-two"], 1))

    def test_real_case_reindex_done_with_helpers_alive(self):
        here = Path(__file__).parent
        jobs, queue = {}, []
        for line in (here / "fixtures/status-reindex.txt").read_text().splitlines():
            if line.startswith("Queue "):
                queue = line[6:].split(", ")
            elif not line.startswith("Running job "):
                jobs.setdefault(line.split(" ", 1)[0], []).append(line.split(" ", 1)[1])
        for job in queue:
            self.plan(job)
        self.queue(*queue)
        said = (here / "fixtures/turn-connections-2.log").read_text()
        self.world(running=["sampleapp-reindex"], jobs=jobs, bot={"sampleapp-connections": said})
        self.ticks(1)
        self.assertEqual((self.calls(), self.calls("door")[-2]), ([], "stop --job sampleapp-reindex"))
        self.world(bot={})
        self.ticks(1)
        self.assertEqual(self.calls(), ["sampleapp-connections"])

    def test_repair_job_of_a_listed_job_is_stopped_too(self):
        self.world(running=["job-one-fix"], jobs={"job-one": ["last result REVIEW FIX FIRST abc"],
                                                  "job-one-fix": ["keeper alive", "last result DONE"]})
        self.ticks(2)
        self.assertEqual((self.calls("door").count("stop --job job-one-fix"), self.calls()), (1, ["job-two"]))

    def test_stop_is_only_for_done_listed_jobs_nobody_waits_on(self):
        for name, lines in (("job-one", ["keeper alive", "last result none"]),
                            ("job-one", ["keeper alive", "last result ASSEMBLY PASSED current"]),
                            ("job-one", ["keeper alive", "paused: budget", "last result DONE"]),
                            ("job-one", ["keeper alive", "last result PERSON person exit 3"]),
                            ("job-one", ["keeper alive", "GO maybe sent", "last result DONE"]),
                            ("job-off-list", ["keeper alive", "last result DONE"])):
            self.world(running=[name], jobs={name: lines}); self.ticks(2)
            self.assertEqual([c for c in self.calls("door") if c.startswith("stop")], [], (name, lines))

    def test_failed_stop_is_tried_once_noted_once_and_costs_no_turn(self):
        self.world(stop="fail", running=["job-one"], jobs={"job-one": ["keeper alive", "last result DONE"]})
        self.ticks(3); self.cfg = R.Config(**vars(self.cfg)); self.ticks(3)
        self.assertEqual((self.calls(), self.calls("door").count("stop --job job-one")), ([], 1))
        self.assertEqual(self.log().count("helpers did not stop"), 1)
        self.world(running=[], jobs={"job-one": ["keeper ended", "last result DONE"]}); self.ticks(1)
        self.assertEqual(self.calls(), ["job-two"])

    def test_busy_door_lock_is_not_a_used_try(self):
        self.world(stop="busy", running=["job-one"], jobs={"job-one": ["keeper alive", "last result DONE"]})
        self.ticks(3)
        self.assertEqual((self.calls("door").count("stop --job job-one"), self.calls()), (2, ["job-two"]))

    # C2: the door busy with another job costs nothing
    def test_door_busy_with_any_other_job_costs_no_model_call_and_no_hold(self):
        self.world(running=["job-off-list"], jobs={"job-off-list": ["keeper alive", "last result DONE"]})
        self.ticks(10)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.log().count("job-off-list is still running"), 1)
        self.world(running=[]); self.ticks(1)
        self.assertEqual(self.calls(), ["job-one"])

    def test_turn_that_ends_with_the_door_busy_elsewhere_is_not_counted(self):
        for how in ("RUNNER: WAIT (the door is busy)", "RUNNER: HOLD the door is busy"):
            (self.cfg.state / "state.json").unlink(missing_ok=True)
            self.world(bot={"job-one": how}, running=[], joins="job-off-list"); self.ticks(1)
            entry = json.loads((self.cfg.state / "state.json").read_text())["jobs"]["job-one"]
            self.assertEqual((entry["same"], entry["hold"]), (0, None), how)

    def test_second_runner_is_refused(self):
        with R.lock(self.cfg):
            with self.assertRaises(BlockingIOError):
                with R.lock(self.cfg):
                    pass

    # C3
    def test_off_switch(self):
        (self.home / "etc/OFF").touch(); self.ticks(3)
        self.assertEqual((self.calls(), self.calls("door")), ([], []))

    def test_empty_missing_and_broken_list(self):
        for text in ("", "\n \n", "Bad Name\njob-one\n"):
            (self.home / "plans/QUEUE.txt").write_text(text); self.ticks(3)
        (self.home / "plans/QUEUE.txt").unlink(); self.ticks(3)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.log().count("QUEUE fault"), 1)

    def test_all_done_and_missing_plan(self):
        self.world(jobs={j: ["last result DONE"] for j in JOBS}); self.ticks(3)
        self.queue("job-four"); self.ticks(3)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.log().count("no plan"), 1)

    # C4
    def test_owner_waits_are_noted_once_and_not_retried(self):
        for line in ("paused: budget", "last result PERSON person exit 3", "last result ALARM x",
                     "GO maybe sent", "GO sending with no live door"):
            self.world(jobs={"job-one": [line]}); self.ticks(3)
            self.assertEqual(self.calls(), [], line)
        self.assertEqual(self.log().count("job-one waits for the owner: paused: budget"), 1)

    def test_bot_hold_is_kept_until_the_door_state_changes(self):
        self.world(bot={"job-one": "RUNNER: HOLD dot is unreachable"}); self.ticks(5)
        self.assertEqual(self.calls(), ["job-one"])
        self.assertEqual(self.log().count("dot is unreachable"), 2)  # the turn line and one note
        self.world(bot={}, jobs={"job-one": ["last result none"]}); self.ticks(1)
        self.assertEqual(self.calls(), ["job-one", "job-one"])

    # C5
    def test_failed_job_stops_after_three_turns_without_change(self):
        for how in ("nothing", "crash"):
            (self.home / "calls.log").unlink(missing_ok=True)
            (self.cfg.state / "state.json").unlink(missing_ok=True)
            self.world(bot={"job-one": how}); self.ticks(10)
            self.assertEqual(self.calls(), ["job-one"] * 3, how)

    def test_job_and_day_limits(self):
        self.cfg.job_max = 100; self.cfg.day_max = 4
        for i in range(9):
            self.world(bot={"job-one": "nothing"}, jobs={"job-one": [f"last result step {i}"]}); self.ticks(1)
        self.assertEqual(len(self.calls()), 4)
        self.cfg.day_max = 100; self.cfg.job_max = 6
        for i in range(9):
            self.world(jobs={"job-one": [f"last result more {i}"]}); self.ticks(1)
        self.assertEqual(len(self.calls()), 6)

    # C12: what the helper raises while nobody else can move it reaches the bot
    def stuck(self, *lines, last="last result PERSON person exit 3 2027-01-01T17:10:38+00:00 needs a person: app-connections-fix", **world):
        state = self.cfg.home / "state/job-one-fix"
        state.mkdir(parents=True, exist_ok=True)
        (state / "job.json").write_text(json.dumps({"published": {"ids": ["app-connections-fix"]}}))
        (state / "1-keeper.log").write_text("".join(line + "\n" for line in lines))
        self.world(jobs={"job-one": ["last result REVIEW FIX FIRST abc"], "job-one-fix": [last]}, **world)

    def real(self):
        return (Path(__file__).parent / "fixtures/keeper-connections-fix.log").read_text().splitlines()

    def test_real_case_blocked_reply_starts_one_bot_turn_with_the_text(self):
        self.stuck(*self.real()[:2], last="last result none", bot={"job-one": "RUNNER: WAIT"})
        self.ticks(4)
        self.assertEqual(self.calls(), ["job-one"])
        self.assertIn("Command is outside the sealed Cargo acceptance contract", self.prompts()[0])
        self.assertIn("job-one-fix", self.prompts()[0])

    def test_real_case_needs_a_person_gets_one_turn_although_the_door_says_person(self):
        self.stuck(*self.real(), bot={"job-one": "RUNNER: WAIT"})
        self.ticks(5)
        self.assertEqual(self.calls(), ["job-one"])
        self.assertIn("needs a person", self.prompts()[0])
        self.assertIn("waits for the owner", self.log())

    def test_a_reason_that_comes_after_the_bare_call_gets_its_own_turn(self):
        bare = '{"at": "x", "needs_a_person": ["app-connections-fix"]}'
        self.stuck(bare, bot={"job-one": "RUNNER: HOLD nothing to see"})
        self.ticks(3)
        self.assertEqual(len(self.calls()), 1)
        self.stuck(bare, '{"at": "y", "reply": "KEEPER AB2CD3 BLOCKED app-connections-fix the test forbids it"}',
                   bot={"job-one": "RUNNER: WAIT"})
        self.ticks(3)
        self.assertEqual(len(self.calls()), 2)
        self.assertIn("the test forbids it", self.prompts()[1])

    def test_a_waiting_runner_sees_the_call_on_its_next_tick(self):
        self.stuck('{"at": "x", "needs_a_person": []}', last="last result none", bot={"job-one": "RUNNER: WAIT"},
                   wait=["Still waiting"] * 9)
        self.ticks(3)
        self.assertEqual(len(self.calls()), 1)
        (self.cfg.home / "state/job-one-fix/1-keeper.log").write_text("\n".join(self.real()[:2]) + "\n")
        self.ticks(1)
        self.assertEqual(len(self.calls()), 2)
        self.assertLessEqual(R.Config.wait_minutes, 3)

    def test_a_turn_without_an_answer_does_not_use_up_the_call(self):
        self.stuck(*self.real(), bot={"job-one": "crash"})
        self.ticks(2)
        self.assertEqual(len(self.calls()), 2)

    def test_a_bot_that_keeps_failing_on_a_call_is_held_after_three_turns(self):
        self.stuck(*self.real(), bot={"job-one": "crash"})
        self.ticks(12)
        self.assertEqual(len(self.calls()), 3)

    def test_an_owner_label_beside_an_old_blocked_reply_stays_with_the_owner(self):
        for tail in ("DOT_UNREACHED", "app-connections-fix, DOT_UNREACHED"):
            self.stuck(*self.real(), last="last result PERSON person exit 3 2027 needs a person: " + tail)
            self.ticks(3)
            self.assertEqual(self.calls(), [], tail)

    def test_calls_only_the_owner_can_answer_stay_with_the_owner(self):
        for lines, last in ((['{"at":"x","needs_a_person":["DOT_UNREACHED"]}'], "last result PERSON needs a person: DOT_UNREACHED"),
                            (self.real(), "last result ALARM line_guard exit 3")):
            self.stuck(*lines, last=last)
            self.ticks(2)
            self.assertEqual(self.calls(), [], last)

    # C13
    def words(self, **change):
        (self.home / "etc/stand-new-jobs-ok").touch()
        real = json.loads((Path(__file__).parent / "fixtures/job-words-published.json").read_text())
        (self.home / "state/job-one/job.json").write_text(json.dumps(real | change))

    def test_real_case_the_turn_is_told_the_plan_is_already_sent(self):
        self.words(); self.world(bot={"job-one": "RUNNER: HOLD duplicate id"}); self.ticks(3)
        self.assertEqual(len(self.calls()), 1)  # a turn that was told and still holds stays held
        self.assertIn("already published job-one", self.prompts()[0])
        self.assertNotIn("run ask (", self.prompts()[0])
        self.assertIn("do not run check or publish", self.prompts()[0])
        self.assertIn("run answer", self.prompts()[0])

    def test_a_corrected_plan_is_asked_and_sent_like_a_new_one(self):
        path = self.home / "state/job-one/job.json"
        self.words()
        plan = json.loads(path.read_text())["published"]
        run = {"go": "sent", "stopped": True, "programs": {}}
        self.words(published=plan | {"after_runs": 1}, runs=[run], ask={})
        self.assertIn("run ask (", R.sent_plan(self.cfg, "job-one")[1])
        self.words(published=plan | {"after_runs": 1}, runs=[run, run])
        self.assertIsNone(R.sent_plan(self.cfg, "job-one"))

    def test_a_hold_made_without_knowing_the_plan_was_sent_gets_one_more_turn(self):
        self.words(); self.world(bot={"job-one": "RUNNER: HOLD duplicate id"})
        R.save(self.cfg, {"jobs": {"job-one": {"turns": 2, "same": 1, "wait": False, "hold": {
            "print": R.fingerprint(self.cfg, ["job-one"], {"job-one": ["last result ASSEMBLY PASSED current"]}),
            "why": "job-one is already on the line"}}}})
        self.ticks(3)
        self.assertEqual(len(self.calls()), 1)

    def test_a_turn_that_publishes_and_then_holds_stays_held(self):
        real = (Path(__file__).parent / "fixtures/job-words-published.json").read_text()
        bot = self.home / "claude"  # this turn publishes the plan itself, then holds
        bot.write_text(bot.read_text().replace('how = world.get', f'(home / "state/job-one/job.json").write_text({real!r})\nhow = world.get'))
        self.plan("job-one", published=False); (self.home / "etc/stand-new-jobs-ok").touch()
        self.world(bot={"job-one": "RUNNER: HOLD Dot answered something else"}); self.ticks(3)
        self.assertEqual(len(self.calls()), 1)

    def test_a_turn_that_publishes_a_repair_and_then_holds_stays_held(self):
        real = (Path(__file__).parent / "fixtures/job-words-published.json").read_text()
        (self.home / "etc/stand-new-jobs-ok").touch()
        bot = self.home / "claude"  # this turn publishes job-one-fix, then holds
        bot.write_text(bot.read_text().replace('how = world.get',
            '(home / "state/job-one-fix").mkdir(exist_ok=True)\n'
            f'(home / "state/job-one-fix/job.json").write_text({real!r})\n'
            'world["jobs"]["job-one-fix"] = ["last result ASSEMBLY PASSED current"]\n'
            '(home / "world.json").write_text(json.dumps(world))\nhow = world.get'))
        self.plan("job-one-fix", published=False)
        self.world(bot={"job-one": "RUNNER: HOLD Dot answered something else"}); self.ticks(3)
        self.assertEqual(len(self.calls()), 1)

    def test_a_hold_placed_while_sending_was_off_is_cleared_once_it_is_on(self):
        self.words(); (self.home / "etc/stand-new-jobs-ok").unlink()
        self.world(bot={"job-one": "RUNNER: HOLD sending is off"}); self.ticks(3)
        self.assertEqual(len(self.calls()), 1)
        (self.home / "etc/stand-new-jobs-ok").touch(); self.ticks(3)
        self.assertEqual(len(self.calls()), 2)

    def test_a_doubtful_read_back_or_switched_off_sending_adds_nothing(self):
        self.words(ask={"code": "X", "uncertain": True}); self.world(bot={"job-one": "nothing"}); self.ticks(1)
        self.assertNotIn("already published", self.prompts()[0])
        self.words(); (self.home / "etc/stand-new-jobs-ok").unlink(); self.ticks(1)
        self.assertNotIn("already published", self.prompts()[-1])

    def test_after_go_or_before_publish_nothing_is_added(self):
        self.words(runs=[{"go": "sent"}]); self.world(bot={"job-one": "nothing"}); self.ticks(1)
        self.assertNotIn("already published", self.prompts()[0])

    def test_day_limit_covers_a_full_day_and_the_per_job_guards_stay(self):
        self.assertEqual((R.Config.day_max, R.Config.job_max, R.Config.same_max), (200, 12, 3))

    def test_turn_time_limit(self):
        self.cfg.turn_seconds = 1; self.world(bot={"job-one": "sleep"})
        start = time.monotonic(); self.ticks(1)
        self.assertLess(time.monotonic() - start, 10)
        self.assertIn("time limit", self.log())

    # C6
    def test_waiting_costs_no_model_and_survives_a_restart(self):
        self.world(bot={"job-one": "RUNNER: WAIT"}, wait=["Still waiting", "Still waiting"]); self.ticks(3)
        self.assertEqual((self.calls(), self.calls("door").count("wait --job job-one --minutes 2")), (["job-one"], 2))
        self.cfg = R.Config(**vars(self.cfg))  # a new process reads state.json again
        self.world(wait=["DONE: run result"], bot={}); self.ticks(2)
        self.assertEqual(self.calls(), ["job-one", "job-one"])

    def test_real_answers_with_a_reason_are_waits(self):
        # The three turn logs the server wrote for sampleapp-documents on 2027-01-01.
        for number in (1, 2, 3):
            (self.home / "calls.log").unlink(missing_ok=True)
            (self.cfg.state / "state.json").unlink(missing_ok=True)
            said = (Path(__file__).parent / f"fixtures/turn-documents-{number}.log").read_text()
            self.world(bot={"job-one": said}); self.ticks(3)
            self.assertEqual((self.calls(), self.calls("door").count("wait --job job-one --minutes 2")),
                             (["job-one"], 2), number)

    def test_reasons_after_more_and_the_last_mark_wins(self):
        self.cfg.pause_seconds = 300
        self.world(bot={"job-one": "RUNNER: WAIT (old)\nRUNNER: MORE (review can run)"}); self.ticks(2)
        self.assertEqual((self.calls(), self.calls("door").count("wait --job job-one --minutes 2")),
                         (["job-one"] * 2, 0))

    def test_unusable_answer_is_followed_by_a_pause_that_survives_a_restart(self):
        for how in ("all good, waiting now", "RUNNER: WAITING", "crash"):
            (self.home / "calls.log").unlink(missing_ok=True)
            (self.cfg.state / "state.json").unlink(missing_ok=True)
            self.cfg.pause_seconds = 300
            self.world(bot={"job-one": how}); self.ticks(3)
            self.cfg = R.Config(**vars(self.cfg)); self.ticks(3)
            self.assertEqual(self.calls(), ["job-one"], how)
            saved = json.loads((self.cfg.state / "state.json").read_text())
            saved["jobs"]["job-one"]["not_before"] = time.time() - 1
            (self.cfg.state / "state.json").write_text(json.dumps(saved)); self.ticks(1)
            self.assertEqual(self.calls(), ["job-one"] * 2, how)

    def test_killed_mid_turn_carries_on_with_the_same_job(self):
        self.world(bot={"job-one": "sleep"})
        argv = [sys.executable, R.__file__, "--home", str(self.home), "--state", str(self.cfg.state), "--etc",
                str(self.home / "etc"), "--name", "stand", "--claude", self.cfg.claude, "--python", sys.executable]
        process = subprocess.Popen(argv, stdout=subprocess.DEVNULL)
        deadline = time.monotonic() + 10
        while not self.calls() and time.monotonic() < deadline:
            time.sleep(0.05)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=10), 0)
        self.assertEqual(json.loads((self.cfg.state / "state.json").read_text())["jobs"]["job-one"]["turns"], 1)
        self.world(bot={}); self.ticks(2)
        self.assertEqual(self.calls(), ["job-one", "job-one", "job-two"])

    def test_broken_state_file_starts_nothing(self):
        (self.cfg.state / "state.json").write_text("{"); self.ticks(2)
        self.assertEqual(self.calls(), [])

    # C7
    def test_new_job_is_held_and_send_commands_are_off_until_the_marker(self):
        self.plan("job-one", published=False); self.ticks(3)
        self.assertEqual(self.calls(), [])
        self.plan("job-one"); self.ticks(1)
        argv = json.loads((self.home / "argv.json").read_text())["argv"]
        allowed = " ".join(argv)
        for word in ("publish", "ask", "go", "resume", "stop"):
            self.assertNotIn(f"--home {self.home} {word}:*", allowed)
        self.assertIn(f"--home {self.home} review:*", allowed)
        (self.home / "etc/stand-new-jobs-ok").touch(); self.plan("job-two", published=False); self.ticks(1)
        self.assertIn(f"--home {self.home} go:*", " ".join(json.loads((self.home / "argv.json").read_text())["argv"]))

    # C8, C9
    def test_bot_command_has_guard_and_no_bypass(self):
        self.ticks(1)
        seen = json.loads((self.home / "argv.json").read_text())
        argv = seen["argv"]
        self.assertEqual(seen["key"], "from-door-sh")
        self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertIn("--strict-mcp-config", argv)
        self.assertNotIn("bypass", " ".join(argv).lower())
        self.assertNotIn("dangerously", " ".join(argv))
        # "//" is Claude Code's form for a rule on an absolute path
        for part in ("plans/**", "memory/**", "MEMORY.md"):
            self.assertIn(f"Edit(/{self.home}/{part})", argv)
        for root in ("~", f"/{self.home.parent}"):
            self.assertIn(f"Read({root}/.ssh/**)", argv)
        allowed = argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")]
        self.assertFalse({"Read", "Grep", "Glob"} & set(allowed))
        self.assertEqual([a for a in allowed if a.startswith("Read(")],
                         [f"Read(/{self.home}/**)", f"Read(/{self.home.parent}/line/factory/**)"])
        hooks = json.loads(argv[argv.index("--settings") + 1])["hooks"]
        for event, mode in (("PreToolUse", "pre"), ("Stop", "stop")):
            self.assertIn(f"popcorn_guard.py {mode} --home {self.home}", hooks[event][0]["hooks"][0]["command"])
        self.assertEqual({c.split()[0] for c in self.calls("door")}, {"status"})


PLANNER = """
import sys as _s
ids = [line.split("  ")[0] for line in (home / "plans/SECTIONS.txt").read_text().splitlines()]
path = home / "plans/MAP.json"
if "Write or mend" in argv[1]:
    path.write_text(json.dumps({"jobs": [
        {"name": "app-notes", "needs": [], "sections": [ids[0]], "gaps": [{"question": "Where are notes kept?"}]},
        {"name": "app-search", "needs": ["app-notes"], "sections": [ids[1]], "gaps": []}],
        "owner": {}, "not_software": {ids[2]: "a price"}}))
elif "open gaps" in argv[1]:
    data = json.loads(path.read_text())
    data["jobs"][0]["gaps"][0].update(answer="in a folder", source="https://example.org/docs")
    path.write_text(json.dumps(data))
else:
    folder = home / "plans" / re.search(r"plan for job ([a-z-]+) in", argv[1])[1]
    (folder / "tests").mkdir(parents=True)
    for name in ("SPEC.md", "tasks.json", "tests/test_a.py", "good"): (folder / name).write_text("x")
print("RUNNER: MORE")
"""


class WholePlan(Stand):
    """C14 to C17: an empty list and a whole plan must end in a whole build, with nobody feeding it."""
    def setUp(self):
        super().setUp()
        self.queue(); self.world(jobs={})
        self.cfg.plan = self.home / "whole-plan"; self.cfg.plan.mkdir()
        (self.cfg.plan / "plan.md").write_text("# Notes\nKeep.\n# Search\nFind.\n# Price\nTen.\n")
        (self.cfg.etc / "stand-new-jobs-ok").touch()
        self.planner(PLANNER)

    def planner(self, text):
        (self.home / "planner.py").write_text(text)

    def test_a_whole_plan_is_cut_researched_planned_and_built_by_itself(self):
        self.ticks(12)
        self.assertEqual(self.calls(), ["app-notes", "app-search"])
        self.assertEqual(len(self.calls("planner")), 4)  # map, research, two plans
        self.assertIn("the whole plan is built; 1 sections are left out", self.log())
        self.ticks(3)
        self.assertEqual(len(self.calls("planner")), 4)

    def test_a_dropped_section_keeps_it_from_building_anything(self):
        self.planner(PLANNER.replace('{ids[2]: "a price"}', "{}"))
        self.ticks(12)
        self.assertEqual(self.calls(), [])
        self.assertIn("not on the map: plan.md#", self.prompts()[-1])
        self.assertIn("planning the map is held: 3 turns changed nothing", self.log())

    def test_an_owner_question_waits_without_the_model_and_is_not_called_built(self):
        self.planner(PLANNER.replace('"not_software": {ids[2]: "a price"}', '"not_software": {}'
                                     ).replace('"owner": {}', '"owner": {ids[2]: "what does it cost?"}'))
        self.ticks(12)
        turns = len(self.calls("planner"))
        self.ticks(3)
        self.assertEqual((self.calls(), len(self.calls("planner"))), (["app-notes", "app-search"], turns))
        self.assertIn("the plan waits for the owner: plan.md#", self.log())
        self.assertNotIn("the whole plan is built", self.log())

    def test_a_plan_the_door_refuses_never_reaches_the_list(self):
        self.planner(PLANNER.replace(', "good")', ")").replace("mkdir(parents=True)", "mkdir(parents=True, exist_ok=True)"))
        self.ticks(12)
        self.assertEqual(self.calls(), [])
        self.assertEqual((self.home / "plans/QUEUE.txt").read_text(), "")
        self.assertIn("SPEC.md is thin", self.prompts()[-1])

    def test_a_planning_turn_can_search_but_not_send(self):
        self.ticks(1)
        seen = json.loads((self.home / "argv.json").read_text())
        allowed = " ".join(seen["argv"])
        self.assertIn("WebSearch", allowed)
        self.assertIn(f"Read(/{Path(R.plan_map.__file__).parent}/**)", allowed)  # the map's form
        for word in ("publish", "ask", "go", "stop"):
            self.assertNotIn(f"{self.home} {word}:*", allowed)

    def planned(self):
        return json.loads((self.cfg.state / "planned.json").read_text())

    def test_a_planning_turn_may_write_the_map_and_its_own_job_only(self):
        for turns, writes in ((1, ["plans/MAP.json"]), (1, ["plans/MAP.json"]),
                              (1, ["plans/MAP.json", "plans/app-notes/**"])):
            self.ticks(turns)
            seen = json.loads((self.home / "argv.json").read_text())
            allowed = seen["argv"][seen["argv"].index("--allowedTools"):seen["argv"].index("--disallowedTools")]
            self.assertEqual([a for a in allowed if a.startswith(("Edit", "Write"))],
                             [f"Edit(/{self.home}/{part})" for part in writes])
            self.assertEqual(seen["planning"].split(), writes)
            self.assertIn(f"Edit(/{self.home}/plans/QUEUE.txt)", seen["argv"][seen["argv"].index("--disallowedTools"):])

    def test_a_new_part_of_the_plan_cannot_hide_under_a_finished_job(self):
        self.ticks(12)
        self.assertEqual(sorted(self.planned()), ["app-notes", "app-search"])
        (self.cfg.plan / "plan.md").write_text("# Notes\nKeep.\n# Search\nFind.\n# Price\nTen.\n# Share\nSend.\n")
        self.planner(PLANNER.replace('"sections": [ids[0]]', '"sections": [ids[0], ids[3]]'))
        self.ticks(12)
        self.assertEqual(self.log().count("the whole plan is built"), 1)
        self.assertIn("app-notes was already written for", self.prompts()[-1])
        self.assertEqual(self.calls(), ["app-notes", "app-search"])

    def test_a_job_built_before_the_map_earns_no_credit(self):
        self.world(jobs={"app-notes": ["last result DONE"]})
        self.ticks(12)
        self.assertNotIn("the whole plan is built", self.log())
        self.assertIn("app-notes is older than this map", self.prompts()[-1])

    def test_a_changed_plan_is_mapped_again(self):
        self.ticks(12)
        (self.cfg.plan / "plan.md").write_text("# Notes\nKeep.\n# Search\nFind.\n# Price\nTwenty.\n")
        self.ticks(1)
        self.assertEqual(len(self.calls("planner")), 5)

    def test_planning_reads_the_newest_plan_and_stops_when_it_cannot(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@example.org", "-c", "commit.gpgsign=false",
                            *args], check=True, capture_output=True)
        origin, clone = self.home / "origin", self.home / "clone"
        git("init", "-q", "-b", "line", str(origin))
        (origin / "plan").mkdir(); (origin / "plan/plan.md").write_text("# Notes\nKeep.\n")
        git("-C", str(origin), "add", "."); git("-C", str(origin), "commit", "-qm", "one")
        git("clone", "-q", str(origin), str(clone))
        (origin / "plan/plan.md").write_text("# Notes\nKeep.\n# Search\nFind.\n# Price\nTen.\n")
        git("-C", str(origin), "commit", "-qam", "two")
        self.cfg.plan = clone / "plan"
        self.ticks(1)
        self.assertIn("Price", (self.home / "plans/SECTIONS.txt").read_text())
        self.assertIn(f"Read(/{clone}/**)", json.loads((self.home / "argv.json").read_text())["argv"])
        origin.rename(self.home / "gone")
        self.ticks(1)
        self.assertEqual(len(self.calls("planner")), 1)
        self.assertIn("cannot fetch the newest plan", self.log())

    def test_off_switch_stops_planning_too(self):
        (self.cfg.etc / "OFF").touch(); self.ticks(3)
        self.assertEqual(self.calls("planner"), [])

    def test_without_a_plan_folder_nothing_changes(self):
        self.cfg.plan = None; self.ticks(3)
        self.assertEqual(self.calls("planner"), [])
        self.assertIn("the list is empty", self.log())


if __name__ == "__main__":
    unittest.main()
