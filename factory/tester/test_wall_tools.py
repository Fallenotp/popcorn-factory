import json
from importlib.machinery import SourceFileLoader
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import gate
import in_wall
import tester
import wall_tools


IDENTITY = "a" * 64
SEED = "b" * 64
ORIGIN = "git@github.com:example/Sample.git"


class WallToolsTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.row = {"name": "sample", "checkout": str(self.root / "projects/sample"),
                    "line": "factory/popcorn-line", "origin": ORIGIN, "line_only_assembly": True}

    def test_tools_are_opt_in_and_sample_only(self):
        old = tester.Tester(self.root, [{"name": "popcorn", "checkout": str(self.root / "projects/popcorn"),
                                       "line": "factory/popcorn-line"}]).projects[0]
        self.assertIsNone(old.config_error)
        self.assertIsNone(old.test_tools)
        accepted = tester.Tester(self.root, [dict(self.row, test_tools={"identity_sha256": IDENTITY,
                                                                        "seed_sha256": SEED})]).projects[0]
        self.assertIsNone(accepted.config_error)
        self.assertEqual(accepted.test_tools.seed_sha256, SEED)
        for bad in (None, {}, {"identity_sha256": "not-a-digest"},
                    {"identity_sha256": IDENTITY, "path": "/etc"}):
            with self.subTest(bad=bad):
                project = tester.Tester(self.root, [dict(self.row, test_tools=bad)]).projects[0]
                self.assertIsNotNone(project.config_error)
        rejected = tester.Tester(self.root, [dict(self.row, origin="git@github.com:Other/Sample.git",
                                                  test_tools={"identity_sha256": IDENTITY})]).projects[0]
        self.assertIsNotNone(rejected.config_error)

    def test_only_gate_poll_gets_the_tools_argument(self):
        loop = tester.Tester(self.root, [dict(self.row, test_tools={"identity_sha256": IDENTITY})])
        project = loop.projects[0]
        loop.remember_origin = Mock(return_value=ORIGIN)
        loop.valid_checkout = Mock(return_value=True)
        loop.check_remote = Mock()
        line = "refs/heads/factory/popcorn-line"
        loop.git = Mock(return_value=(0, f"sha\t{line}\n"))
        run = Mock(return_value=(0, json.dumps({"status": "checked", "judged": [], "tips": {line: "sha"},
                                               "waiting_parts": 0})))
        loop.command_for = Mock(return_value=run)
        self.assertFalse(loop.look(project))
        argv = run.call_args.args[0]
        self.assertEqual(json.loads(argv[argv.index("--test-tools") + 1]), {"identity_sha256": IDENTITY})
        self.assertNotIn("--test-tools", loop.git.call_args.args)

    def test_gate_packs_tools_outside_repository_source(self):
        from wall_tools import Tools

        source = self.root / "source"
        source.mkdir()
        (source / "tools.json").write_text('{"identity_sha256":"spoof"}')
        (source / "tools").mkdir()
        jobs = self.root / "jobs"
        jobs.mkdir()
        settings = Tools(IDENTITY, SEED)

        def check_job(job_id):
            job = jobs / job_id
            self.assertEqual(json.loads((job / "tools.json").read_text()), settings.payload())
            self.assertEqual((job / "tools").readlink(), Path("/opt/popcorn/sample-toolchain"))
            self.assertIn("spoof", (job / "src/tools.json").read_text())
            return "success", None

        with patch.object(gate, "JOBS", jobs), patch.object(gate, "WALL", self.root / "outcomes"), \
                patch("wall_tools.validate_host"), patch.object(gate, "wall_result", side_effect=check_job):
            self.assertEqual(gate.run_wall(["cargo", "--version"], source, tools=settings), ("success", None))
        self.assertEqual(list(jobs.iterdir()), [])

    def test_legacy_environment_ignores_repository_settings(self):
        job = self.root / "job"
        source = job / "src"
        source.mkdir(parents=True)
        (source / "tools.json").write_text("{}")
        with patch.object(in_wall, "JOB", job):
            self.assertEqual(in_wall.child_environment(source), {
                "PATH": in_wall.PATH, "HOME": str(source), "PYTHONDONTWRITEBYTECODE": "1",
            })

    def test_seed_pair_is_rejected_before_the_room(self):
        (self.root / "seed").mkdir()
        identity = self.root / "toolchain-identity.json"
        identity.write_text("{}")
        receipt = self.root / "seed/seed.json"
        receipt.write_text(json.dumps({"identity": {"toolchain_receipt": "d" * 64}}))
        tool_pin = wall_tools.sha256(identity)
        with patch.object(wall_tools, "TRUSTED_UID", os.getuid()):
            with self.assertRaisesRegex(ValueError, "Seed belongs to a different toolchain"):
                wall_tools.validate_identity(self.root, wall_tools.Tools(tool_pin, wall_tools.sha256(receipt)))
            receipt.write_text(json.dumps({"identity": {"toolchain_receipt": tool_pin}}))
            wall_tools.validate_identity(self.root, wall_tools.Tools(tool_pin, wall_tools.sha256(receipt)))

    def test_configured_cargo_preflight_prevents_starting_the_check(self):
        job = self.root / "job"
        (job / "src").mkdir(parents=True)
        (job / "cmd.json").write_text('["python3","acceptance.py"]')
        with patch.object(in_wall, "JOB", job), patch.object(in_wall.ctypes, "CDLL") as library, \
                patch.object(in_wall.tempfile, "mkdtemp", return_value=str(self.root)), \
                patch.object(in_wall, "child_environment", return_value={"CARGO_HOME": "/tmp/cargo-home"}), \
                patch.object(in_wall.subprocess, "run", return_value=SimpleNamespace(returncode=1)) as probe, \
                patch.object(in_wall.subprocess, "Popen") as start:
            library.return_value.prctl.return_value = 0
            self.assertEqual(in_wall.run(), 125)
        self.assertEqual(probe.call_args.args[0], ["/measure/cargo", "--version"])
        start.assert_not_called()

    def test_only_trusted_metadata_enables_fixed_settings(self):
        job = self.root / "job"
        job.mkdir()
        (job / "tools.json").write_text(json.dumps({"identity_sha256": IDENTITY, "seed_sha256": SEED}))
        config = self.root / "cargo-home"
        with patch.object(in_wall, "JOB", job), patch.object(wall_tools, "CONFIG", config), \
                patch.object(wall_tools, "verify_room_bundle") as verify:
            env = in_wall.child_environment(self.root)
        verify.assert_called_once_with(wall_tools.Tools(IDENTITY, SEED))
        self.assertEqual(env["PATH"], "/measure:/measure/toolchain/rust/bin:/usr/bin:/bin")
        self.assertEqual(env["CARGO_NET_OFFLINE"], "true")
        self.assertEqual(env["CARGO_BUILD_JOBS"], "1")
        self.assertEqual(env["SAMPLE_SEED_SHA256"], SEED)
        self.assertEqual(config.joinpath("config.toml").read_text(), wall_tools.CARGO_CONFIG)
        (job / "tools.json").unlink()
        (job / "tools.json").symlink_to(config / "config.toml")
        with patch.object(in_wall, "JOB", job), self.assertRaises(ValueError):
            in_wall.child_environment(self.root)

    def test_pass_cache_varies_only_for_configured_tools(self):
        old = gate.pass_marker("tree", "python")
        context = gate.PROJECT_TOOLS.set(wall_tools.Tools(IDENTITY))
        try:
            cold = gate.pass_marker("tree", "python")
        finally:
            gate.PROJECT_TOOLS.reset(context)
        context = gate.PROJECT_TOOLS.set(wall_tools.Tools(IDENTITY, SEED))
        try:
            self.assertNotIn(gate.pass_marker("tree", "python"), (old, cold))
        finally:
            gate.PROJECT_TOOLS.reset(context)
        self.assertNotEqual(cold, old)
        self.assertEqual(gate.pass_marker("tree", "python"), old)

    def test_gate_cli_rejects_tools_on_another_checkout(self):
        settings = json.dumps({"identity_sha256": IDENTITY})
        with patch.object(gate, "LINUX", True), patch.dict(os.environ, {"POPCORN_ORIGIN": ORIGIN}), \
                patch.object(gate, "poll") as poll, patch("sys.stdout"):
            args = ["poll", "--repo", str(self.root), "--line-only-assembly", "--test-tools", settings]
            self.assertEqual(gate.main(args), 1)
        poll.assert_not_called()

    def test_cargo_rejects_unsafe_target_and_workspace_override(self):
        loader = SourceFileLoader("wall_cargo_test", str(Path(wall_tools.__file__).with_name("wall_cargo")))
        namespace = {"__name__": "wall_cargo_test", "__file__": loader.path}
        exec(loader.get_code(namespace["__name__"]), namespace)
        args = ["test", "--workspace", "--locked", "--offline", "--target-dir", str(self.root / "target")]
        with self.assertRaisesRegex(ValueError, "outside the current private"):
            namespace["acceptance_target"](args, self.root)
        (self.root / ".cargo").mkdir()
        (self.root / ".cargo/config.toml").symlink_to(self.root / "missing")
        with self.assertRaisesRegex(ValueError, "overrides sealed"):
            namespace["reject_workspace_config"](self.root)

    def test_tools_path_rejects_mutable_and_linked_inputs(self):
        import wall_tools

        directory = self.root / "tools"
        directory.mkdir(mode=0o755)
        with patch.object(wall_tools, "TRUSTED_UID", os.getuid()):
            wall_tools.trusted_directory(directory)
            directory.chmod(0o777)
            with self.assertRaises(ValueError):
                wall_tools.trusted_directory(directory)
            directory.chmod(0o755)
            link = self.root / "alias"
            link.symlink_to(directory)
            with self.assertRaises(ValueError):
                wall_tools.trusted_directory(link)

    def test_wrong_lock_never_creates_seed_target(self):
        import wall_tools

        work = self.root / "workspace"
        work.mkdir()
        target = self.root / "target"
        with patch.object(wall_tools, "verify_seed", side_effect=ValueError("seed key differs")), \
                patch.object(wall_tools, "copy_target") as copy:
            with self.assertRaisesRegex(ValueError, "seed key differs"):
                wall_tools.stage_target(work, target, SEED)
        copy.assert_not_called()
        self.assertFalse(target.exists())

    def test_verified_seed_is_copied_only_to_the_named_target(self):
        import wall_tools

        target = self.root / "target"
        seed = self.root / "seed"
        (seed / "target").mkdir(parents=True)
        (seed / "target/external.rlib").write_bytes(b"registry-only")
        with patch.object(wall_tools, "verify_seed", return_value=seed) as verify:
            wall_tools.stage_target(self.root / "workspace", target, SEED)
        verify.assert_called_once_with(self.root / "workspace", SEED)
        self.assertEqual((target / "external.rlib").read_bytes(), b"registry-only")
        (target / "external.rlib").write_bytes(b"private-change")
        self.assertEqual((seed / "target/external.rlib").read_bytes(), b"registry-only")


if __name__ == "__main__":
    unittest.main()
