import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reelpost.errors import ReelpostError
from reelpost.fetch import local_file

REMOTE = "/far/away/my clip.mp4"


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = Path(self.tmp.name) / "calls"
        self.use("import sys; open(sys.argv[1], 'a').write(sys.argv[2] + '\\n'); sys.stdout.write('video')")

    def use(self, script):
        command = shlex.join([Path(sys.executable).as_posix(), "-c", script, self.calls.as_posix()])
        patch = mock.patch.dict(os.environ, {"REELPOST_CONFIG_DIR": self.tmp.name, "REELPOST_FETCH_COMMAND": command})
        patch.start()
        self.addCleanup(patch.stop)

    def test_fetches_a_missing_file_once(self):
        first = local_file(REMOTE)
        self.assertEqual(first.name, "my clip.mp4")
        self.assertEqual(first.read_text(), "video")
        self.assertEqual(local_file(REMOTE), first)
        self.assertEqual(self.calls.read_text(), REMOTE + "\n")

    def test_leaves_a_local_file_alone(self):
        here = Path(self.tmp.name) / "here.mp4"
        here.touch()
        self.assertEqual(local_file(here), here)
        self.assertFalse(self.calls.exists())

    def test_does_nothing_without_the_setting(self):
        with mock.patch.dict(os.environ, {"REELPOST_FETCH_COMMAND": ""}):
            self.assertEqual(local_file(REMOTE), Path(REMOTE))

    def test_a_failed_fetch_keeps_nothing(self):
        self.use("import sys; sys.stdout.write('half'); sys.exit('no such file')")
        with self.assertRaisesRegex(ReelpostError, "no such file"):
            local_file(REMOTE)
        self.assertEqual([p for p in (Path(self.tmp.name) / "fetched").rglob("*") if p.is_file()], [])

    def test_a_copy_older_than_a_day_is_deleted(self):
        old = local_file(REMOTE)
        os.utime(old.parent, (0, 0))
        local_file("/far/away/other.mp4")
        self.assertFalse(old.exists())


if __name__ == "__main__":
    unittest.main()
