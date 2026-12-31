"""Exercise the tester and Linux gate against two disposable Git servers."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import gate
import test_gate
import tester

ROOT = Path(__file__).resolve().parent
LINE = "factory/popcorn-line"


class ProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.root / "etc"
        self.config.mkdir()
        self.trace = self.root / "transport"
        ssh = self.root / "pretend-ssh"
        ssh.write_text(
            f"#!{sys.executable}\n"
            "import os, shlex, sys\n"
            "from pathlib import Path\n"
            "root = Path(__file__).parent\n"
            "args = sys.argv[1:]\n"
            "key = Path(args[args.index('-i') + 1]).name\n"
            "command, repo = shlex.split(args[-1])\n"
            "assert args[-2] == 'git@github.com'\n"
            "assert command in ('git-upload-pack', 'git-receive-pack')\n"
            "with (root / 'transport').open('a') as out:\n"
            "    print(repo, command, key, file=out)\n"
            "assert key == Path(repo).stem.lower() + '_ed25519'\n"
            "os.execvp(command, [command, str(root / Path(repo).name)])\n"
        )
        ssh.chmod(0o700)
        self.enterContext(patch.object(tester, "SSH", str(ssh), create=True))
        self.enterContext(patch.object(tester, "CONFIG", self.config / "projects.json"))
        self.enterContext(patch.dict(os.environ, GIT_SSH_COMMAND="/usr/bin/false"))
        gate = self.root / "fake_wall.py"
        signing = self.root / "fixture-signing"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(signing)],
            check=True,
            capture_output=True,
        )
        gate.write_text(
            f"import sys\nsys.path.insert(0, {str(ROOT)!r})\n"
            "import gate\ngate.LINUX = True\n"
            "gate.run_wall = lambda *args: ('success', None)\n"
            f"gate.PASSED = gate.Path({str(self.root / 'passed')!r})\n"
            f"gate.SIGNING_KEY = gate.Path({str(signing)!r})\n"
            "sys.exit(gate.main())\n"
        )
        self.enterContext(patch.object(tester, "GATE", gate))

    def row(self, name):
        key = self.config / (name + "_ed25519")
        key.touch(mode=0o600)
        return dict(
            name=name,
            checkout=str(self.root / "projects" / name),
            line=LINE,
            line_only_assembly=True,
            origin=f"git@github.com:fixture/{name}.git",
            ssh_key=str(key),
        )

    def server(self, name):
        row = self.row(name)
        repo = test_gate.GateTest()
        repo.setUp()
        self.addCleanup(repo.tearDown)
        repo.push_branch("dot/hello", {"app/hello.py": "answer = 42\n"})
        shutil.copytree(repo.origin, self.root / (name + ".git"))
        checkout = Path(row["checkout"])
        shutil.copytree(repo.work, checkout)
        test_gate.git(checkout, "remote", "set-url", "origin", row["origin"])
        return row

    def test_two_projects_poll_repair_and_publish_with_separate_keys(self):
        rows = [self.server(name) for name in ("sample", "archive")]
        loop = tester.Tester(self.root, rows)
        loop.tick()
        for project in loop.projects:
            self.assertIsNone(project.last_error)
            remote = self.root / (project.name + ".git")
            self.assertEqual(
                test_gate.git(remote, "show", LINE + ":app/hello.py"), "answer = 42"
            )
            self.assertNotIn("factory/assembled", test_gate.git(remote, "branch"))
            shutil.rmtree(project.checkout / ".git")
        trace = self.trace.read_text().splitlines()
        for name in ("sample", "archive"):
            self.assertIn(f"fixture/{name}.git git-receive-pack {name}_ed25519", trace)
            self.assertGreaterEqual(
                trace.count(f"fixture/{name}.git git-upload-pack {name}_ed25519"), 2
            )
        self.trace.write_text("")
        loop.tick()
        for project in loop.projects:
            self.assertIsNone(project.last_error)
            self.assertTrue((project.checkout / ".git").is_dir())
            self.assertIn(
                f"fixture/{project.name}.git git-upload-pack {project.name}_ed25519",
                self.trace.read_text(),
            )
        self.assertEqual(os.environ["GIT_SSH_COMMAND"], "/usr/bin/false")

    def test_bad_settings_never_reach_transport_or_stop_the_next_project(self):
        good = self.server("archive")
        bad = self.row("sample")
        for change in (
            {"ssh_key": good["ssh_key"]},
            {"ssh_key": None},
            {"ssh_key": ""},
            {"ssh_key": bad["ssh_key"] + " -v"},
            {"origin": good["origin"]},
            {"origin": "git@other.invalid:fixture/sample.git"},
            {"origin": ""},
            {"line": "main"},
            {"name": "../sample"},
            {"checkout": good["checkout"]},
            {"line_only_assembly": "false"},
        ):
            with self.subTest(change=change):
                loop = tester.Tester(self.root, [{**bad, **change}, good])
                loop.tick()
                self.assertTrue(loop.projects[0].last_error)
                self.assertTrue(loop.projects[1].last_good_look)
                self.assertIsNone(loop.projects[1].last_error)
                self.assertNotIn("sample", self.trace.read_text())

    def test_wrong_origin_or_push_destination_refused_before_network(self):
        row = self.server("sample")
        for option in ("url", "pushurl"):
            with self.subTest(option=option):
                test_gate.git(
                    row["checkout"],
                    "config",
                    "remote.origin." + option,
                    "git@github.com:elsewhere/sample.git",
                )
                loop = tester.Tester(self.root, [row])
                loop.tick()
                self.assertTrue(loop.projects[0].last_error)
                self.assertFalse(self.trace.exists())
                test_gate.git(
                    row["checkout"], "remote", "set-url", "origin", row["origin"]
                )

    def test_clone_refuses_rewritten_origin(self):
        row = self.row("sample")
        project = tester.Tester(self.root, [row])
        project.projects_dir.mkdir()
        with patch.dict(
            os.environ,
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "url.git@github.com:elsewhere/.insteadOf",
                "GIT_CONFIG_VALUE_0": "git@github.com:fixture/",
            },
        ):
            project.tick()
        self.assertIn("origin", project.projects[0].last_error.lower())
        self.assertFalse(self.trace.exists())

    def test_alias_cannot_select_popcorn_key(self):
        row = self.row("id")
        loop = tester.Tester(self.root, [row])
        loop.tick()
        self.assertIn("key", loop.projects[0].last_error.lower())

    def test_checkout_symlink_loop_does_not_break_polling(self):
        bad = self.row("other")
        valid = self.server("sample")
        loop = tester.Tester(self.root, [bad, valid])
        link = Path(bad["checkout"])
        link.symlink_to(link)
        loop.tick()
        self.assertTrue(loop.projects[0].last_error)
        self.assertTrue(loop.projects[1].last_good_look)

    def test_gate_rechecks_fetch_and_push_destinations(self):
        row = self.server("sample")
        project = tester.Tester(self.root, [row]).projects[0]
        project_dir = project.checkout
        with patch.dict(os.environ, tester.child_env(project)):
            for verb, option in (("fetch", "url"), ("push", "pushurl")):
                with self.subTest(verb=verb):
                    test_gate.git(
                        project_dir,
                        "config",
                        "remote.origin." + option,
                        "git@github.com:elsewhere/sample.git",
                    )
                    with self.assertRaises(gate.JudgmentError):
                        gate.git(project_dir, verb, "origin", LINE, check=False)
                    self.assertFalse(self.trace.exists())
                    test_gate.git(
                        project_dir, "remote", "set-url", "origin", row["origin"]
                    )

    def test_invalid_rows_cannot_disable_a_healthy_project(self):
        valid = self.server("sample")
        invalid = [None, {}, {"checkout": 4}, self.row("other")]
        invalid[-1]["origin"] = "git@github.com:fixture/other.git"
        Path(invalid[-1]["checkout"]).symlink_to(valid["checkout"])
        loop = tester.Tester(self.root, [*invalid, valid])
        loop.tick()
        self.assertTrue(all(p.last_error for p in loop.projects[:-1]))
        self.assertIsNone(loop.projects[-1].last_error)
        self.assertTrue(loop.projects[-1].last_good_look)

    def test_key_path_cannot_fall_back_to_service_identity(self):
        row = self.row("sample")
        key = Path(row["ssh_key"])
        key.unlink()
        for kind in ("absent", "symlink", "public"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    key.symlink_to(self.row("archive")["ssh_key"])
                if kind == "public":
                    key.unlink()
                    key.touch(mode=0o644)
                loop = tester.Tester(self.root, [row])
                loop.tick()
                self.assertIn("key", loop.projects[0].last_error.lower())
                self.assertFalse(self.trace.exists())

    def test_unkeyed_project_inherits_legacy_transport(self):
        row = self.server("sample")
        del row["ssh_key"]
        loop = tester.Tester(self.root, [row])
        loop.tick()
        self.assertIn("remote tips", loop.projects[0].last_error)
        self.assertFalse(self.trace.exists())


class InstallerTests(unittest.TestCase):
    def test_project_test_failure_blocks_install_before_settings_change(self):
        script = (ROOT / "install.sh").read_text()
        checks = script[script.index("env -i PATH=") : script.index("if ! getent passwd")]
        with tempfile.TemporaryDirectory() as tmp:
            release = Path(tmp)
            (release / "test_tester.py").write_text("print('legacy suite ran')\n")
            (release / "test_projects.py").write_text(
                "raise AssertionError('project regression')\n"
            )
            result = subprocess.run(
                ["sh", "-ec", checks],
                cwd=release,
                env={"release": tmp, "PATH": "/usr/bin:/bin"},
                capture_output=True,
                text=True,
            )
            self.assertIn("legacy suite ran", result.stdout)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("project regression", result.stderr)

    def test_settings_roll_back_before_previous_service_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config"
            config.mkdir()
            current = config / "projects.json"
            supplied = root / "input.json"
            supplied.write_text('[{"name":"next"}]\n')
            script = (ROOT / "install.sh").read_text()
            self.assertIn("--projects", script)
            # Execute the installer's own transaction with a fake service manager.
            functions = script[
                script.index("rollback() {") : script.index(
                    'if [ "${1-}" = --remove ]; then'
                )
            ]
            transaction = script[
                script.index(
                    'if [ -n "$previous" ]; then systemctl stop'
                ) : script.index('if ! /usr/bin/python3 -IB - "$state/alive.json"')
            ]
            harness = (
                """
set -eu
tester=popcorn-tester.service
config=$PWD/config
stage= other= settings_backup= settings_stage=$PWD/staged
settings=$PWD/input.json
previous=earlier release=next switched=no changed=no
put_units() { :; }
probe_wall() { :; }
verify_sudoers() { :; }
switch_current() { echo "$1" > version; }
systemctl() {
    if [ "$1" = enable ]; then
        cat "$config/projects.json" >> starts
        if [ "$(cat version)" = next ] && [ "$fail" = yes ]; then return 1; fi
    fi
}
"""
                + functions
                + transaction
            )
            for fail in ("no", "yes"):
                with self.subTest(fail=fail):
                    current.write_text("[]\n")
                    shutil.copyfile(supplied, root / "staged")
                    (root / "starts").write_text("")
                    result = subprocess.run(
                        ["sh", "-c", harness],
                        cwd=root,
                        capture_output=True,
                        text=True,
                        env={**os.environ, "fail": fail},
                    )
                    self.assertEqual(
                        result.returncode, int(fail == "yes"), result.stderr
                    )
                    prior = "[]\n"
                    new = supplied.read_text()
                    self.assertEqual(
                        current.read_text(), prior if fail == "yes" else new
                    )
                    self.assertEqual(
                        (root / "starts").read_text(),
                        new + (prior if fail == "yes" else ""),
                    )
                    backups = list(config.glob("projects.backup.*"))
                    self.assertTrue(any(p.read_text() == prior for p in backups))
