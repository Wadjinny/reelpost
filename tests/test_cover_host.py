import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from reelpost.cover_host import public_files, start_file_server, stop_process, wait_until_reachable
from reelpost.errors import ReelpostError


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

    def test_public_files_closes_the_tunnel_without_raising(self):
        process = self._start_process()
        with tempfile.TemporaryDirectory() as tmp:
            cover = Path(tmp) / "cover.jpg"
            cover.write_bytes(b"jpeg")
            with (
                mock.patch(
                    "reelpost.cover_host.start_quick_tunnel",
                    return_value=(process, "https://demo.trycloudflare.com"),
                ),
                mock.patch("reelpost.cover_host.wait_until_reachable") as check,
            ):
                with public_files(cover=cover) as urls:
                    self.assertEqual(urls.cover_url, "https://demo.trycloudflare.com/cover.jpg")
                    self.assertIsNone(process.poll())
                    check.assert_called_once_with(urls.cover_url, b"jpeg", process)
        self.assertIsNotNone(process.poll())

    def test_public_files_closes_the_tunnel_when_the_url_does_not_work(self):
        process = self._start_process()
        with tempfile.TemporaryDirectory() as tmp:
            cover = Path(tmp) / "cover.jpg"
            cover.write_bytes(b"jpeg")
            with (
                mock.patch("reelpost.cover_host.start_quick_tunnel", return_value=(process, "https://demo.invalid")),
                mock.patch("reelpost.cover_host.wait_until_reachable", side_effect=ReelpostError("no")),
                self.assertRaises(ReelpostError),
            ):
                with public_files(cover=cover):
                    self.fail("the cover must not be used")
        self.assertIsNotNone(process.poll())

    def test_own_tunnel_uses_the_hostname_and_hides_the_token(self):
        process = self._start_process()
        with tempfile.TemporaryDirectory() as tmp:
            cover = Path(tmp) / "cover.jpg"
            cover.write_bytes(b"jpeg")
            with (
                mock.patch("reelpost.cover_host.shutil.which", return_value="cloudflared"),
                mock.patch("reelpost.cover_host.subprocess.Popen", return_value=process) as popen,
                mock.patch("reelpost.cover_host.start_quick_tunnel") as quick,
                mock.patch("reelpost.cover_host.wait_until_reachable"),
            ):
                with public_files(cover=cover, hostname="cover.example.com", token="SECRET-TOKEN") as urls:
                    self.assertEqual(urls.cover_url, "https://cover.example.com/cover.jpg")
        quick.assert_not_called()
        self.assertNotIn("SECRET-TOKEN", " ".join(popen.call_args.args[0]))
        self.assertEqual(popen.call_args.kwargs["env"]["TUNNEL_TOKEN"], "SECRET-TOKEN")
        self.assertIsNotNone(process.poll())

    def test_own_tunnel_needs_both_settings(self):
        for settings in ({"hostname": "cover.example.com"}, {"token": "SECRET-TOKEN"}):
            with self.subTest(settings), self.assertRaisesRegex(ReelpostError, "Set both"):
                with public_files(cover=Path("cover.jpg"), **settings):
                    self.fail("the cover must not be used")


class VideoTests(unittest.TestCase):
    def test_serves_only_the_named_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "clip.mp4"
            video.write_bytes(b"0123456789" * 300_000)
            server = start_file_server({"/abc.mp4": (video, "video/mp4")})
            try:
                base = f"http://127.0.0.1:{server.server_address[1]}"
                answer = requests.get(base + "/abc.mp4", timeout=5)
                self.assertEqual(answer.content, video.read_bytes())
                self.assertEqual(answer.headers["Content-Type"], "video/mp4")
                self.assertEqual(requests.get(base + "/ready", timeout=5).content, b"reelpost")
                self.assertEqual(requests.get(base + "/cover.jpg", timeout=5).status_code, 404)
                self.assertEqual(requests.get(base + "/clip.mp4", timeout=5).status_code, 404)
            finally:
                server.shutdown()
                server.server_close()

    def test_a_video_alone_gets_an_address_nobody_can_guess(self):
        with (
            mock.patch("reelpost.cover_host.start_quick_tunnel", return_value=(mock.Mock(), "https://demo.invalid")),
            mock.patch("reelpost.cover_host.stop_process"),
            mock.patch("reelpost.cover_host.wait_until_reachable") as check,
            public_files(video=Path("clip.MP4")) as urls,
        ):
            self.assertIsNone(urls.cover_url)
            self.assertRegex(urls.video_url, r"^https://demo\.invalid/[0-9a-f]{32}\.mp4$")
            self.assertEqual(check.call_args.args[:2], ("https://demo.invalid/ready", b"reelpost"))


class ReachableTests(unittest.TestCase):
    def check(self, answers, *, exit_code=None):
        clock = [0.0]
        calls = []

        def get(url, timeout):
            calls.append(clock[0])
            answer = answers[min(len(calls), len(answers)) - 1]
            if isinstance(answer, Exception):
                raise answer
            return mock.Mock(status_code=answer[0], content=answer[1])

        def sleep(seconds):
            clock[0] += seconds

        process = mock.Mock(poll=lambda: exit_code)
        wait_until_reachable("https://demo.invalid/cover.jpg", b"jpeg", process, get=get, sleep=sleep, now=lambda: clock[0])
        return calls

    def test_retries_until_the_cover_downloads(self):
        calls = self.check([requests.ConnectionError(), (530, b"error"), (200, b"jpeg")])
        self.assertEqual(calls, [5, 8, 11])

    def test_rejects_another_page_served_with_status_200(self):
        with self.assertRaisesRegex(ReelpostError, "HTTP 200"):
            self.check([(200, b"<html>")])

    def test_gives_up_when_the_name_never_exists(self):
        with self.assertRaisesRegex(ReelpostError, "ConnectionError.*--thumbnail-url"):
            self.check([requests.ConnectionError()])

    def test_stops_at_once_when_cloudflared_exits(self):
        with self.assertRaisesRegex(ReelpostError, "cloudflared stopped"):
            self.check([], exit_code=1)


if __name__ == "__main__":
    unittest.main()
