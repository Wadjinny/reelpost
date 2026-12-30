import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reelpost.cover_host import public_cover, stop_process


class StopTunnelTests(unittest.TestCase):
    def _start_process(self):
        # A real process, started like cloudflared, so the platform's own kill path runs.
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            start_new_session=True,
        )
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def test_stops_a_running_process(self):
        process = self._start_process()
        stop_process(process)
        self.assertIsNotNone(process.poll())

    def test_ignores_a_process_that_already_exited(self):
        process = self._start_process()
        process.kill()
        process.wait()
        stop_process(process)

    def test_public_cover_closes_the_tunnel_without_raising(self):
        process = self._start_process()
        with tempfile.TemporaryDirectory() as tmp:
            cover = Path(tmp) / "cover.jpg"
            cover.write_bytes(b"jpeg")
            with mock.patch(
                "reelpost.cover_host.start_quick_tunnel",
                return_value=(process, "https://demo.trycloudflare.com"),
            ):
                with public_cover(cover) as url:
                    self.assertEqual(url, "https://demo.trycloudflare.com/cover.jpg")
                    self.assertIsNone(process.poll())
        self.assertIsNotNone(process.poll())


if __name__ == "__main__":
    unittest.main()
