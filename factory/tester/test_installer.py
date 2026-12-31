import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


class InstallerTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.archive = self.root / "example.tar"
        self.installer = self.root / "install_toolchain.py"
        if (HERE / self.installer.name).is_file():
            shutil.copyfile(HERE / self.installer.name, self.installer)
        self.make_archive("archive/component/bin/cargo")

    def make_archive(self, name):
        with tarfile.open(self.archive, "w") as archive:
            item = tarfile.TarInfo(name)
            item.size = 3
            item.mode = 0o755
            archive.addfile(item, io.BytesIO(b"bin"))
        with self.archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        pins = [{"archive": self.archive.name, "sha256": digest,
                 "component": "archive/component", "into": "rust"}]
        (self.root / "pins.json").write_text(json.dumps(pins))

    def installer_call(self, action, *arguments):
        return subprocess.run([sys.executable, "-B", str(self.installer), action,
                               str(self.root), *map(str, arguments)], capture_output=True, text=True)

    def install(self):
        return self.installer_call("install", self.root)

    def test_install_repeat_and_rollback(self):
        self.assertEqual(self.install().stdout.strip(), "installed")
        executable = self.root / "toolchain/rust/bin/cargo"
        inode = executable.stat().st_ino
        self.assertEqual(executable.read_bytes(), b"bin")
        self.assertEqual(self.install().stdout.strip(), "already installed")
        self.assertEqual(executable.stat().st_ino, inode)
        self.assertEqual(self.installer_call("rollback").stdout.strip(), "rolled back")
        self.assertFalse(executable.exists())
        self.assertEqual((self.root / "toolchain-rollback/rust/bin/cargo").stat().st_ino, inode)

    def test_invalid_preflight_preserves_existing_install(self):
        self.assertEqual(self.install().returncode, 0)
        self.archive.write_bytes(b"damaged")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("archive checksum mismatch", result.stderr)
        self.assertEqual((self.root / "toolchain/rust/bin/cargo").read_bytes(), b"bin")

    def test_archive_cannot_write_outside_staging(self):
        self.make_archive("archive/../../../escape")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the destination", result.stderr)
        self.assertFalse((self.root / "escape").exists())
        self.assertFalse((self.root / "toolchain").exists())

    def test_rollback_refuses_modified_tree(self):
        self.assertEqual(self.install().returncode, 0)
        executable = self.root / "toolchain/rust/bin/cargo"
        executable.write_bytes(b"changed")
        self.assertNotEqual(self.installer_call("rollback").returncode, 0)
        self.assertTrue(executable.exists())


if __name__ == "__main__":
    unittest.main()
