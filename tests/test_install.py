"""install.sh, always with a temporary HOME and without the network."""

import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Install(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="artemis-unit-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.link = self.home / ".local/bin/artemis"
        self.program = self.home / ".local/lib/artemis"
        self.archive = self.home / "main.tar.gz"
        with tarfile.open(self.archive, "w:gz") as archive:
            for name in ("artemis", "install.sh", "lib", "guest"):
                archive.add(ROOT / name, f"artemis-main/{name}")

    def run_script(self, *args, piped=True, **more):
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "ARTEMIS_ARCHIVE": self.archive.as_uri(), **more}
        script = (ROOT / "install.sh").read_text() if piped else None
        command = ["sh", "-s", "--", *args] if piped else [str(ROOT / "install.sh"), *args]
        return subprocess.run(command, input=script, env=env, cwd=self.home, capture_output=True, text=True)

    def test_from_a_pipe(self):
        for _ in range(2):   # the second time is an update
            done = self.run_script()
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(self.link.resolve(), self.program / "artemis")
        self.assertEqual([path.name for path in self.program.parent.iterdir()], ["artemis"])
        self.assertEqual(subprocess.run([self.link, "--help"], capture_output=True).returncode, 0)
        self.assertEqual(self.run_script("--uninstall").returncode, 0)
        self.assertFalse(self.link.is_symlink() or self.program.exists())

    def test_failed_download_keeps_the_old_copy(self):
        self.run_script()
        (self.home / "broken").write_text("not an archive")
        for archive in ("missing", "broken"):
            done = self.run_script(ARTEMIS_ARCHIVE=(self.home / archive).as_uri())
            self.assertEqual(done.returncode, 1)
            self.assertTrue((self.program / "artemis").is_file())
            self.assertEqual([path.name for path in self.program.parent.iterdir()], ["artemis"])

    def test_half_a_script_does_nothing(self):
        script = (ROOT / "install.sh").read_text()
        cut = script[:script.rindex("main ")]
        subprocess.run(["sh"], input=cut, env={"HOME": str(self.home), "PATH": os.environ["PATH"]}, text=True)
        self.assertFalse((self.home / ".local").exists())

    def test_other_files_stay(self):
        self.program.mkdir(parents=True)
        self.assertEqual(self.run_script().returncode, 1)
        self.program.rmdir()
        self.link.parent.mkdir(parents=True)
        self.link.write_text("mine")
        for args in ((), ("--uninstall",)):
            self.assertEqual(self.run_script(*args).returncode, 1)
            self.assertEqual(self.link.read_text(), "mine")

    def test_install_replaces_dead_artemis_checkout_link(self):
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to(self.home / "deleted-checkout/artemis")
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.link.resolve(), self.program / "artemis")
        self.assertTrue(self.link.is_file())

    def test_uninstall_removes_dead_artemis_checkout_link(self):
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to(self.home / "deleted-checkout/artemis")
        done = self.run_script("--uninstall")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(self.link.is_symlink())

    def test_unrelated_symlinks_stay(self):
        self.link.parent.mkdir(parents=True)
        live = self.home / "artemis"
        live.write_text("not Artemis")
        for target in (live, self.home / "deleted-checkout/something-else"):
            self.link.symlink_to(target)
            for args in ((), ("--uninstall",)):
                done = self.run_script(*args)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertEqual(self.link.readlink(), target)
            self.link.unlink()
        self.assertEqual(live.read_text(), "not Artemis")

    def test_from_a_checkout(self):
        self.assertEqual(self.run_script(piped=False).returncode, 0)
        self.assertEqual(self.link.resolve(), ROOT / "artemis")
        self.assertFalse(self.program.exists())
        self.assertEqual(self.run_script("--uninstall", piped=False).returncode, 0)
        self.assertFalse(self.link.is_symlink())


if __name__ == "__main__":
    unittest.main()
