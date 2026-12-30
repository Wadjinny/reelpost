import contextlib
import http.server
import io
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from PIL import Image

from mp4util import write_movie
from reelpost import tiktok
from reelpost.cli import main
from reelpost.errors import ReelpostError
from test_cli import TOKEN_ENV

# The parts of TikTok Studio's form that reelpost touches, with the same names and behaviour.
FORM = """<!doctype html><meta charset=utf-8>
<input type=file accept=".mp4,.mov" onchange="document.querySelector('#form').hidden = false">
<div id=form hidden>
  <div data-e2e=upload_status_container><span>Uploaded</span></div>
  <div data-e2e=caption_container><div contenteditable=true><div data-block=true>clip</div></div></div>
  <div data-e2e=cover_container><img src="data:,old"><span onclick="document.querySelector('#dialog').hidden = false">Edit cover</span></div>
  <div data-e2e=video_visibility_container>
    <button role=combobox onclick="document.querySelector('#options').hidden = false">Everyone</button></div>
  <div id=options hidden><div role=option>Everyone</div><div role=option>Friends</div><div role=option>Only you</div></div>
  <div data-e2e=advanced_settings_container><span onclick="document.querySelector('#more').hidden = false">Show more</span></div>
  <div id=more hidden><div data-e2e=aigc_container><div class=Switch__content aria-checked=false
    onclick="this.setAttribute('aria-checked', 'true')">AI</div></div></div>
  <div data-e2e=schedule_container><label onclick="document.querySelector('#allow').hidden = false">Schedule</label>
    <div id=pickers hidden><div aria-label="Select date" aria-expanded=false onclick="openPicker(this, 'date')">Dec 30, 2026</div>
      <div aria-label="Select time" aria-expanded=false onclick="openPicker(this, 'time')">21:10</div></div></div>
  <div id=allow hidden>Allow your video to be saved for scheduled posting?<button onclick="this.parentNode.hidden = true;
    document.querySelector('#pickers').hidden = false; document.querySelector('[data-e2e=post_video_button]').textContent = 'Schedule'">Allow</button></div>
  <div id=picker></div>
  <button data-e2e=post_video_button onclick="window.posts = (window.posts || 0) + 1; history.pushState({}, '', '/tiktokstudio/content'); showPosts()">Post</button>
</div>
<div id=dialog hidden><input type=file accept="image/jpeg, image/png">
  <button onclick="document.querySelector('[data-e2e=cover_container] img').src = 'data:,new'">Save</button></div>
<script>
  function showPosts() {
    const link = document.createElement('a');
    link.href = '/@brand/video/123';
    link.textContent = [...document.querySelectorAll('[data-block]')].map(line => line.textContent).join(' ');
    document.body.append(link);
  }
  // Starts in December 2026 and offers days up to January 9, 2027.
  let month = new Date(2026, 11, 1), opener;
  const LAST = new Date(2027, 0, 9), picker = document.querySelector('#picker');
  addEventListener('keydown', event => { if (event.key === 'Escape' && opener) { picker.replaceChildren(); opener.ariaExpanded = 'false'; } });
  function openPicker(from, kind) {
    opener = from;
    opener.ariaExpanded = 'true';
    if (kind === 'date') return drawMonth();
    const part = (name, count, step, index) => [...Array(count).keys()].map(n => {
      const text = String(n * step).padStart(2, '0');
      return `<button role=option aria-label="${name} ${text}" onclick="const t = opener.textContent.split(':'); t[${index}] = '${text}'; opener.textContent = t.join(':')">${text}</button>`;
    }).join('');
    picker.innerHTML = part('Hours', 24, 1, 0) + part('Minutes', 12, 5, 1);
  }
  function drawMonth() {
    const name = month.toLocaleString('en-US', {month: 'long'});
    let days = '';
    for (let n = -3; n <= 40; n++) {
      const day = new Date(month.getFullYear(), month.getMonth(), n), outside = day.getMonth() !== month.getMonth();
      days += `<button class=DatePicker__day data-outside=${outside} ${day > LAST ? 'disabled' : ''} onclick="opener.ariaExpanded = 'false';
        opener.textContent = '${name.slice(0, 3)} ${day.getDate()}, ${month.getFullYear()}'; picker.replaceChildren()">${day.getDate()}</button>`;
    }
    picker.innerHTML = `<div class=DatePicker__title><button>${name}</button> <button>${month.getFullYear()}</button></div>
      <button aria-label="Next month" onclick="month.setMonth(month.getMonth() + 1); drawMonth()">next</button>${days}`;
  }
  const editor = document.querySelector('[contenteditable]');
  editor.addEventListener('paste', event => {
    event.preventDefault();
    editor.replaceChildren(...event.clipboardData.getData('text/plain').split('\\n').map(line => {
      const block = document.createElement('div');
      block.dataset.block = true;
      block.textContent = line;
      return block;
    }));
  });
  document.querySelectorAll('[role=option]').forEach(option => option.addEventListener('click', () => {
    document.querySelector('[role=combobox]').textContent = option.textContent;
    document.querySelector('#options').hidden = true;
  }));
</script>"""

CAPTION = 'Été 🎬 "quoted"\nsecond line #science\n\n#facts'


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(self.server.body.encode())

    def log_message(self, *args):
        pass


class TikTokCase(unittest.TestCase):
    def setUp(self):
        # Chrome can hold a profile file for a moment after it closes.
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        env = {**dict.fromkeys(TOKEN_ENV, ""), "REELPOST_CONFIG_DIR": self.tmp.name}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.video = write_movie(Path(self.tmp.name) / "clip.mp4", timescale=1000, duration=27000)
        self.cover = Path(self.tmp.name) / "cover.jpg"
        Image.new("RGB", (90, 160), "red").save(self.cover, "JPEG")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([str(arg) for arg in argv])
        return code, out.getvalue(), err.getvalue()


class FormTests(TikTokCase):
    """Drive the imitation form in a real, hidden Chrome."""

    def setUp(self):
        super().setUp()
        for name in ("_NOTICE_MS", "_LIST_MS"):
            patch = mock.patch(f"reelpost.tiktok.{name}", 200)
            patch.start()
            self.addCleanup(patch.stop)

    @contextlib.contextmanager
    def form(self, body=FORM):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.body = body
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/tiktokstudio/upload"
        with mock.patch("reelpost.tiktok.TT_UPLOAD_URL", url), contextlib.ExitStack() as stack:
            try:
                page = stack.enter_context(tiktok.studio_page(headless=True))
            except ReelpostError as exc:
                if "Could not open Chrome" in str(exc):
                    self.skipTest("Google Chrome is not installed")
                raise
            tiktok.require_login(page)
            yield page

    def test_fills_everything_and_never_clicks_post(self):
        with self.form() as page:
            with self.assertRaisesRegex(ReelpostError, "Nothing was posted on TikTok"):
                tiktok.publish_tiktok(
                    page, self.video, CAPTION, cover=self.cover, visibility="only-you", ai_generated=True, review_timeout=1
                )
            self.assertEqual("\n".join(page.locator("[contenteditable]").evaluate(tiktok._CAPTION_LINES)), CAPTION)
            self.assertEqual(page.get_by_role("combobox").inner_text(), "Only you")
            self.assertEqual(page.locator("[data-e2e=cover_container] img").get_attribute("src"), "data:,new")
            self.assertEqual(page.locator(".Switch__content").get_attribute("aria-checked"), "true")
            self.assertIsNone(page.evaluate("window.posts ?? null"))

    def test_reports_the_post_once_the_user_clicks(self):
        def click_when_ready(message):
            if "ready" in message:
                tiktok._set_visibility(page, "Friends")  # The user changes their mind.
                page.locator("[data-e2e=post_video_button]").click()

        with self.form() as page:
            result = tiktok.publish_tiktok(page, self.video, CAPTION, log=click_when_ready, review_timeout=10)
        self.assertEqual(result, {"state": "posted", "url": "https://www.tiktok.com/@brand/video/123", "visibility": "friends"})

    def test_fills_in_the_schedule_and_the_user_clicks_it(self):
        when = datetime(2027, 1, 6, 19, 5).astimezone()

        def click_when_ready(message):
            if "click Schedule" in message:
                self.assertIsNone(page.evaluate("window.posts ?? null"))
                self.assertEqual(page.get_by_label("Select date").inner_text(), "Jan 6, 2027")
                self.assertEqual(page.get_by_label("Select time").inner_text(), "19:05")
                page.locator("[data-e2e=post_video_button]").click()

        with self.form() as page:
            result = tiktok.publish_tiktok(page, self.video, CAPTION, schedule_at=when, log=click_when_ready, review_timeout=10)
        self.assertEqual((result["state"], result["publish_at"]), ("scheduled", when.isoformat()))

    def test_a_click_on_the_wrong_hour_is_repeated(self):
        # The list still scrolls during the first click.
        body = FORM.replace("t[${index}] = '${text}'", "t[${index}] = window.scrolled ? '${text}' : '23'; window.scrolled = true")
        self.assertNotEqual(body, FORM)
        when = datetime(2027, 1, 6, 19, 5).astimezone()
        with self.form(body) as page, self.assertRaisesRegex(ReelpostError, "not finished"):
            tiktok.publish_tiktok(page, self.video, CAPTION, schedule_at=when, review_timeout=0)

    def test_a_date_tiktok_does_not_offer_stops(self):
        when = datetime(2027, 1, 10, 10, 0).astimezone()
        with self.form() as page, self.assertRaisesRegex(ReelpostError, "does not offer Jan 10, 2027"):
            tiktok.publish_tiktok(page, self.video, CAPTION, schedule_at=when)

    def test_a_schedule_that_does_not_stick_stops(self):
        body = FORM.replace("opener.textContent = t.join(':')", "")
        when = datetime(2027, 1, 6, 19, 0).astimezone()
        with self.form(body) as page, self.assertRaisesRegex(ReelpostError, "'Jan 6, 2027 21:10' instead of 'Jan 6, 2027 19:00'"):
            tiktok.publish_tiktok(page, self.video, CAPTION, schedule_at=when)

    def test_private_first_posts_for_the_user_only(self):
        with self.form() as page:
            result = tiktok.publish_tiktok(page, self.video, CAPTION, private_first=True, review_timeout=10)
            self.assertEqual(page.evaluate("window.posts"), 1)
        self.assertEqual(result["visibility"], "only-you")

    def test_an_ignored_cover_is_given_again(self):
        body = FORM.replace(
            '<input type=file accept="image/jpeg, image/png">',
            '<input type=file accept="image/jpeg, image/png" onchange="this.nextElementSibling.hidden = !((window.given = (window.given || 0) + this.files.length) > 1)">',
        ).replace("<button onclick=\"document.querySelector('[data-e2e=cover_container]", "<button hidden onclick=\"document.querySelector('[data-e2e=cover_container]")
        self.assertEqual(body.count("<button hidden"), 1)
        with self.form(body) as page:
            page.locator("input[type=file]").first.set_input_files(str(self.video))
            tiktok._set_cover(page, self.cover)
            self.assertEqual(page.locator("[data-e2e=cover_container] img").get_attribute("src"), "data:,new")

    def test_declines_a_cookie_banner_that_covers_the_form(self):
        banner = """<div id=banner style="position:fixed;inset:0;background:teal">Allow cookies?
          <button onclick="window.cookies = 'declined'; this.parentNode.remove()">Decline optional cookies</button>
          <button onclick="window.cookies = 'allowed'; this.parentNode.remove()">Allow all</button></div>"""
        with self.form(FORM.replace("<script>", banner + "<script>")) as page:
            result = tiktok.publish_tiktok(page, self.video, CAPTION, private_first=True, review_timeout=10)
            self.assertEqual(page.evaluate("window.cookies"), "declined")
        self.assertEqual(result["visibility"], "only-you")

    def test_private_first_answers_a_late_question(self):
        done = "window.posts = (window.posts || 0) + 1; history.pushState({}, '', '/tiktokstudio/content'); showPosts()"
        body = FORM.replace(done, "setTimeout(() => document.querySelector('#ask').hidden = false, 1500)")
        body = body.replace("<script>", f'<div id=ask hidden>Continue to post?<button onclick="{done}">Post now</button></div><script>')
        with self.form(body) as page:
            result = tiktok.publish_tiktok(page, self.video, CAPTION, private_first=True, review_timeout=10)
            self.assertEqual(page.evaluate("window.posts"), 1)
        self.assertEqual(result["state"], "posted")

    def test_private_first_never_posts_for_other_people(self):
        # The page passes the check, then turns public just before the click.
        real = tiktok._check

        def check(page, *args):
            real(page, *args)
            page.evaluate("document.querySelector('[role=combobox]').textContent = 'Everyone'")

        with self.form() as page, mock.patch("reelpost.tiktok._check", check):
            with self.assertRaisesRegex(ReelpostError, "Nothing was posted on TikTok"):
                tiktok.publish_tiktok(page, self.video, CAPTION, private_first=True, review_timeout=1)
            self.assertIsNone(page.evaluate("window.posts ?? null"))

    def test_leaving_the_form_without_clicking_post_is_not_a_post(self):
        def leave(message):
            if "ready" in message:
                page.evaluate("history.pushState({}, '', '/tiktokstudio/content')")

        with self.form() as page, self.assertRaisesRegex(ReelpostError, "Nothing was posted on TikTok"):
            tiktok.publish_tiktok(page, self.video, CAPTION, log=leave, review_timeout=1)

    def test_closing_the_window_cancels(self):
        with self.form() as page, self.assertRaisesRegex(ReelpostError, "window was closed. Nothing was posted"):
            tiktok.publish_tiktok(page, self.video, CAPTION, log=lambda m: "ready" in m and page.close())

    def test_an_unconfirmed_click_warns_against_a_second_post(self):
        body = FORM.replace("history.pushState({}, '', '/tiktokstudio/content'); showPosts()", "")

        def click(message):
            if "ready" in message:
                page.locator("[data-e2e=post_video_button]").click()

        with self.form(body) as page, self.assertRaisesRegex(ReelpostError, "Check TikTok before trying again"):
            tiktok.publish_tiktok(page, self.video, CAPTION, log=click, review_timeout=1)

    def test_visibility_that_does_not_stick_stops_with_a_screenshot(self):
        body = FORM.replace("document.querySelector('[role=combobox]').textContent = option.textContent;", "")
        with self.form(body) as page, self.assertRaisesRegex(ReelpostError, "'Everyone' instead of 'Only you'"):
            tiktok.publish_tiktok(page, self.video, CAPTION, visibility="only-you")
        self.assertTrue((Path(self.tmp.name) / "tiktok-error.png").is_file())

    def test_caption_that_changes_stops(self):
        body = FORM.replace("block.textContent = line;", "block.textContent = line.replace('#science', '#sciencefacts');")
        with self.form(body) as page, self.assertRaisesRegex(ReelpostError, "caption on the page is not"):
            tiktok.publish_tiktok(page, self.video, CAPTION)


class CliTikTokTests(TikTokCase):
    def test_tiktok_is_not_a_default_target(self):
        code, out, _ = self.run_cli("publish", self.video, "--dry-run")
        self.assertEqual(code, 0)
        self.assertNotIn("tiktok", out.lower())

    def test_dry_run_says_who_clicks_post(self):
        code, out, _ = self.run_cli("publish", self.video, "--to", "all,tiktok", "--tiktok-visibility", "friends", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("facebook, instagram, youtube, tiktok", out)
        self.assertIn("for you to click Post, visible to friends", out)

    def test_private_first_plan(self):
        argv = ("publish", self.video, "--to", "tiktok", "--tiktok-private-first", "--dry-run")
        code, out, _ = self.run_cli(*argv)
        self.assertEqual(code, 0)
        self.assertIn("posted visible only to you", out)
        code, _, err = self.run_cli(*argv, "--tiktok-visibility", "friends")
        self.assertEqual(code, 1)
        self.assertIn("not both", err)

    def test_schedule(self):
        when = (datetime.now(timezone.utc) + timedelta(days=2)).replace(minute=5, second=0, microsecond=0)
        argv = ("publish", self.video, "--to", "tiktok", "--dry-run", "--schedule")
        code, out, _ = self.run_cli(*argv, when.isoformat())
        self.assertEqual(code, 0)
        self.assertIn("for you to click Schedule", out)
        code, _, err = self.run_cli(*argv, when.replace(minute=7).isoformat())
        self.assertEqual(code, 1)
        self.assertIn("steps of 5 minutes", err)
        code, _, err = self.run_cli(*argv, when.isoformat(), "--tiktok-private-first")
        self.assertEqual(code, 1)
        self.assertIn("not both", err)

    def test_missing_login_stops_before_any_upload(self):
        page = mock.Mock()
        with (
            mock.patch("reelpost.cli.tiktok.studio_page", lambda: contextlib.nullcontext(page)),
            mock.patch("reelpost.cli.tiktok.require_login", side_effect=ReelpostError("TikTok is not logged in.")),
            mock.patch("reelpost.cli._upload") as upload,
        ):
            code, _, err = self.run_cli("publish", self.video, "--to", "tiktok", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("Nothing was published.\nTikTok is not logged in.", err)
        upload.assert_not_called()

    def test_publish_passes_the_job_and_prints_the_result(self):
        page = mock.Mock()
        with (
            mock.patch("reelpost.cli.tiktok.studio_page", lambda: contextlib.nullcontext(page)),
            mock.patch("reelpost.cli.tiktok.require_login"),
            mock.patch("reelpost.cli.tiktok.publish_tiktok", return_value={"state": "posted", "visibility": "only-you"}) as publish,
        ):
            code, out, _ = self.run_cli(
                "publish", self.video, "--to", "tiktok", "-d", "Hello", "--tags", "facts",
                "--thumbnail", self.cover, "--tiktok-visibility", "only-you", "--yes",
            )
        self.assertEqual(code, 0)
        self.assertEqual(publish.call_args.args[2], "Hello\n\n#facts")
        self.assertEqual(publish.call_args.kwargs["cover"], self.cover.resolve())
        self.assertEqual(publish.call_args.kwargs["visibility"], "only-you")
        self.assertIn("posted", out)

    def test_status_and_logout(self):
        tiktok.profile_dir().mkdir()
        self.assertIn("Not logged in", self.run_cli("auth", "status")[1])
        tiktok._login_marker().touch()
        self.assertIn("TikTok         login saved", self.run_cli("auth", "status")[1])
        self.assertIn("Removed the TikTok login", self.run_cli("auth", "logout", "--tiktok")[1])
        self.assertFalse(tiktok.profile_dir().exists())


if __name__ == "__main__":
    unittest.main()
