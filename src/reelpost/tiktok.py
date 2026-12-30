"""Fill in TikTok Studio's upload form in a visible Chrome window.

The user clicks Post. The one exception is a post that only they can see, which they make public on their phone.

TikTok's API keeps posts from unaudited apps private, so this uses the same web page a person would.
The browser profile belongs to reelpost and is separate from the user's own Chrome.
"""

from __future__ import annotations

import shutil
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

from reelpost.config import config_dir
from reelpost.constants import TT_CONFIRM_SECONDS, TT_REVIEW_SECONDS, TT_UPLOAD_URL, TT_VISIBILITY
from reelpost.errors import ReelpostError

_CAPTION = "[data-e2e=caption_container] [contenteditable=true]"
_COVER = "[data-e2e=cover_container]"
_VISIBILITY = "[data-e2e=video_visibility_container] [role=combobox]"
_POST = "[data-e2e=post_video_button]"
_SCHEDULE = "[data-e2e=schedule_container]"
_AI_LABEL = "[data-e2e=aigc_container] .Switch__content"

_DECLINE_COOKIES = "Decline optional cookies"

# How long to look for a message that TikTok only shows the first time.
_NOTICE_MS = 3000
# How long to wait for the list of posts, which only provides the link.
_LIST_MS = 15_000

# Pasted in one go. Typed line by line, Enter picks an entry from TikTok's hashtag suggestions.
_PASTE = """(element, text) => {
  const data = new DataTransfer();
  data.setData("text/plain", text);
  element.dispatchEvent(new ClipboardEvent("paste", {clipboardData: data, bubbles: true, cancelable: true}));
}"""
_CAPTION_LINES = "element => [...element.querySelectorAll('[data-block=true]')].map(line => line.textContent)"
# TikTok shows times in the browser's own zone, so the browser converts.
_LOCAL_TIME = """iso => {
  const when = new Date(iso);
  const month = when.toLocaleString("en-US", {month: "long"});
  const pad = number => String(number).padStart(2, "0");
  return {month, year: String(when.getFullYear()), day: when.getDate(), hour: pad(when.getHours()), minute: pad(when.getMinutes()),
    shown: `${month.slice(0, 3)} ${when.getDate()}, ${when.getFullYear()} ${pad(when.getHours())}:${pad(when.getMinutes())}`};
}"""
# With `only`, a click is stopped inside the page unless the visibility is exactly that.
_NOTE_POST_CLICK = """only => document.addEventListener("click", event => {
  if (!event.target.closest("[data-e2e=post_video_button]")) return;
  const seenBy = document.querySelector("[data-e2e=video_visibility_container] [role=combobox]").innerText.trim();
  if (only && seenBy !== only) {
    event.preventDefault();
    event.stopImmediatePropagation();
    return;
  }
  window.reelpostPostClicked(seenBy);
}, true)"""


def profile_dir() -> Path:
    return config_dir() / "tiktok-chrome"


def has_login() -> bool:
    return _login_marker().is_file()


def clear_login() -> bool:
    profile = profile_dir()
    if not profile.exists():
        return False
    try:
        shutil.rmtree(profile)
    except OSError as exc:
        raise ReelpostError(f"Could not delete the TikTok login. Close the TikTok window and try again. {exc}") from exc
    return True


@contextmanager
def studio_page(*, headless: bool = False):
    """Open the upload page in Chrome, with the login saved in reelpost's own profile."""
    from playwright.sync_api import Error, sync_playwright

    profile = profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        try:
            context = playwright.chromium.launch_persistent_context(
                str(profile),
                channel="chrome",
                headless=headless,
                no_viewport=True,
                locale="en-US",
                args=["--start-maximized"],
            )
        except Error as exc:
            raise ReelpostError(
                "Could not open Chrome for TikTok. Install Google Chrome, and close any TikTok window "
                f"reelpost already opened. {_first_line(exc)}"
            ) from exc
        try:
            page = context.pages[0] if context.pages else context.new_page()
            try:
                page.goto(TT_UPLOAD_URL, wait_until="domcontentloaded")
            except Error as exc:
                raise ReelpostError(f"Could not open TikTok Studio. {_first_line(exc)}") from exc
            yield page
        finally:
            try:
                context.close()
            except Error:
                pass  # The user already closed the window.


def login(*, timeout: float, log) -> None:
    """Wait until the user has logged in to TikTok in the window."""
    from playwright.sync_api import Error

    with studio_page() as page:
        log("Log in to TikTok in the Chrome window. The QR code is the simplest way.")
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                if _form_is_open(page):
                    _login_marker().touch()
                    return
                address = urlparse(page.url)
                if address.netloc.endswith("tiktok.com") and address.path.startswith(("/foryou", "/@")):
                    page.goto(TT_UPLOAD_URL, wait_until="domcontentloaded")
                page.wait_for_timeout(1000)
        except Error as exc:
            raise ReelpostError(f"The TikTok window closed before the login finished. {_first_line(exc)}") from exc
    raise ReelpostError(f"No TikTok login within {timeout:g} seconds. Run `reelpost auth tiktok` again.")


def require_login(page, *, timeout: float = 30) -> None:
    from playwright.sync_api import Error

    deadline = time.monotonic() + timeout
    try:
        while not _form_is_open(page):
            if "/login" in urlparse(page.url).path or time.monotonic() > deadline:
                raise ReelpostError("TikTok is not logged in. Run `reelpost auth tiktok`.")
            page.wait_for_timeout(500)
    except Error as exc:
        raise ReelpostError(f"The TikTok window closed before the upload started. {_first_line(exc)}") from exc


def publish_tiktok(
    page,
    video: Path,
    caption: str,
    *,
    cover: Path | None = None,
    visibility: str = "everyone",
    ai_generated: bool = False,
    private_first: bool = False,
    schedule_at: datetime | None = None,
    timeout: float = 600,
    review_timeout: float = TT_REVIEW_SECONDS,
    log=lambda _message: None,
) -> dict:
    """Fill in the form, then wait for the user to click Post.

    With `private_first` the post is visible to the user only, and this clicks Post.
    With `schedule_at` the button says Schedule, the user still clicks it, and TikTok publishes at that time.
    """
    from playwright.sync_api import Error

    if private_first and schedule_at is not None:
        raise ReelpostError("A private-first TikTok post cannot be scheduled.")
    if private_first:
        visibility = "only-you"

    step = "adding the video"
    try:
        # A new profile gets a cookie banner that covers the lower half of the form. It can appear at any time.
        page.add_locator_handler(
            page.get_by_role("button", name=_DECLINE_COOKIES, exact=True), lambda button: button.click()
        )
        log("tiktok: adding the video")
        page.locator("input[type=file]").first.set_input_files(str(video))
        page.locator(_VISIBILITY).wait_for(timeout=60_000)
        _dismiss(page, "Got it")
        # First, so that a click on Post before the form is ready cannot be more public than asked.
        step = "setting who can see the post"
        _set_visibility(page, TT_VISIBILITY[visibility])
        step = "writing the caption"
        _set_caption(page, caption)
        if cover is not None:
            step = "setting the cover"
            _set_cover(page, cover)
        if ai_generated:
            step = "turning on the AI-generated label"
            _set_ai_label(page)
        if schedule_at is not None:
            step = "setting the schedule"
            _set_schedule(page, schedule_at)
        step = "waiting for the upload"
        page.locator("[data-e2e=upload_status_container]").get_by_text("Uploaded").wait_for(timeout=timeout * 1000)
        step = "checking the form"
        _check(page, caption, TT_VISIBILITY[visibility])
        if schedule_at is not None:
            _check_schedule(page, schedule_at)
        clicks: list[str] = []
        page.expose_function("reelpostPostClicked", clicks.append)
        page.evaluate(_NOTE_POST_CLICK, TT_VISIBILITY["only-you"] if private_first else None)
    except (Error, ReelpostError) as exc:
        raise ReelpostError(
            f"TikTok failed while {step}. Nothing was posted there. {_first_line(exc)}{_screenshot(page)}"
        ) from exc
    if private_first:
        log("tiktok: posting it so that only you can see it")
        try:
            page.locator(_POST).click()
        except Error:
            pass  # The wait below tells whether the click went through.
        return _wait_for_post(page, clicks, caption, min(review_timeout, TT_CONFIRM_SECONDS), confirm=True)
    button = "Post" if schedule_at is None else "Schedule"
    log(f"tiktok: the form is ready. Check it in the Chrome window, then click {button}. Close the window to cancel.")
    result = _wait_for_post(page, clicks, caption, review_timeout)
    if schedule_at is not None:
        # What the form was given. The user can still change it before the click.
        result.update(state="scheduled", publish_at=schedule_at.isoformat())
    return result


def _wait_for_post(page, clicks: list[str], caption: str, timeout: float, *, confirm: bool = False) -> dict:
    from playwright.sync_api import Error

    deadline = time.monotonic() + timeout
    # "Continue to post?" appears some seconds after the click, while TikTok is still checking the video.
    post_now = page.get_by_role("button", name="Post now", exact=True)
    try:
        while time.monotonic() < deadline:
            if confirm and clicks and post_now.is_visible():
                post_now.click()
                confirm = False
            # TikTok opens the list of posts once it has accepted the video.
            if clicks and urlparse(page.url).path.startswith("/tiktokstudio/content"):
                names = {label: name for name, label in TT_VISIBILITY.items()}
                return {
                    "state": "posted",
                    "url": _find_url(page, caption),
                    # What the page said at the click, because the user can change it.
                    "visibility": names.get(clicks[-1], clicks[-1]),
                }
            page.wait_for_timeout(500)
        ending = f"The post was not finished within {timeout / 60:g} minutes."
    except Error:
        ending = "The TikTok window was closed."
    if clicks:
        raise ReelpostError(
            f"{ending} Post was clicked, but TikTok did not confirm it. "
            f"Check TikTok before trying again.{_screenshot(page)}"
        )
    raise ReelpostError(f"{ending} Nothing was posted on TikTok.")


def _find_url(page, caption: str) -> str | None:
    """Read the new post's address from the list of posts. The newest is first."""
    from playwright.sync_api import Error

    wanted = " ".join(caption.split())
    try:
        newest = page.locator("a[href*='/video/']").first
        newest.wait_for(timeout=_LIST_MS)
        if wanted and " ".join(newest.inner_text().split()) == wanted:
            return urljoin("https://www.tiktok.com", newest.get_attribute("href"))
    except Error:
        pass
    return None


def _set_visibility(page, label: str) -> None:
    box = page.locator(_VISIBILITY)
    if box.inner_text().strip() != label:
        box.click()
        page.get_by_role("option", name=label).click()


def _set_caption(page, caption: str) -> None:
    editor = page.locator(_CAPTION)
    editor.click()
    # TikTok starts with the file name as the caption.
    page.keyboard.press("ControlOrMeta+A")
    page.keyboard.press("Backspace")
    if not caption:
        return
    editor.evaluate(_PASTE, caption)
    page.wait_for_timeout(1500)
    page.keyboard.press("Escape")  # Closes the suggestions for a hashtag or mention at the end.


def _set_cover(page, cover: Path) -> None:
    preview = page.locator(f"{_COVER} img").first
    before = preview.get_attribute("src")
    page.locator(_COVER).get_by_text("Edit cover").click()
    # The video input is still in the page, so the image type tells them apart.
    field = page.locator("input[type=file][accept*='image/png']")
    field.wait_for(state="attached")
    save = page.get_by_role("button", name="Save", exact=True)
    for _ in range(3):
        # A busy page can ignore the image. Save only appears once the page has it.
        field.set_input_files(str(cover))
        page.wait_for_timeout(2000)
        if save.is_visible():
            break
        page.wait_for_timeout(3000)
        if save.is_visible():
            break
        field.set_input_files([])  # Chrome reports no change when the same file is set again.
    save.click()
    for _ in range(40):
        if preview.get_attribute("src") != before:
            return
        page.wait_for_timeout(500)
    raise ReelpostError("TikTok kept the old cover.")


def _set_ai_label(page) -> None:
    switch = page.locator(_AI_LABEL)
    if not switch.is_visible():
        page.locator("[data-e2e=advanced_settings_container]").get_by_text("Show more").click()
    if switch.get_attribute("aria-checked") != "true":
        switch.click()
        _dismiss(page, "Turn on")  # An explanation TikTok shows the first time.
    page.wait_for_timeout(500)
    if switch.get_attribute("aria-checked") != "true":
        raise ReelpostError("The label stayed off.")


def _set_schedule(page, when: datetime) -> None:
    box = page.locator(_SCHEDULE)
    box.get_by_text("Schedule", exact=True).click()
    # TikTok asks once whether it may keep the video until then.
    _dismiss(page, "Allow")
    local = page.evaluate(_LOCAL_TIME, when.isoformat())
    if int(local["minute"]) % 5:
        raise ReelpostError("TikTok only offers times in steps of 5 minutes.")
    box.get_by_label("Select date").click()
    title = page.locator(".DatePicker__title")
    for _ in range(3):
        if title.inner_text().split() == [local["month"], local["year"]]:
            break
        page.get_by_role("button", name="Next month").click()
        page.wait_for_timeout(300)
    # Days of the months before and after are in the grid too, with the same number.
    day = page.locator(".DatePicker__day[data-outside=false]").get_by_text(str(local["day"]), exact=True)
    if not day.count() or day.is_disabled():
        raise ReelpostError(f"TikTok does not offer {local['shown']}. It only schedules a limited number of days ahead.")
    day.click()
    _close_picker(page, box.get_by_label("Select date"))
    picker = box.get_by_label("Select time")
    picker.click()
    for part, name in enumerate(("hour", "minute")):
        option = page.get_by_role("option", name=f"{name.title()}s {local[name]}", exact=True)
        for _ in range(3):
            # The lists scroll to the current time, and a click during that lands on another one.
            page.wait_for_timeout(700)
            if picker.inner_text().strip().split(":")[part] == local[name]:
                break
            option.click()
    _close_picker(page, picker)


def _close_picker(page, picker) -> None:
    page.wait_for_timeout(500)
    if picker.get_attribute("aria-expanded") == "true":
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)


def _check_schedule(page, when: datetime) -> None:
    wanted = page.evaluate(_LOCAL_TIME, when.isoformat())["shown"]
    box = page.locator(_SCHEDULE)
    shown = " ".join(box.get_by_label(f"Select {part}").inner_text().strip() for part in ("date", "time"))
    if shown != wanted or page.locator(_POST).inner_text().strip() != "Schedule":
        raise ReelpostError(f"TikTok would publish at {shown!r} instead of {wanted!r}.")


def _check(page, caption: str, label: str) -> None:
    written = "\n".join(page.locator(_CAPTION).evaluate(_CAPTION_LINES))
    if written.strip() != caption.strip():
        raise ReelpostError("The caption on the page is not the one you gave.")
    shown = page.locator(_VISIBILITY).inner_text().strip()
    if shown != label:
        raise ReelpostError(f"The post would be visible to {shown!r} instead of {label!r}.")


def _dismiss(page, name: str) -> None:
    from playwright.sync_api import TimeoutError as NotShown

    try:
        page.get_by_role("button", name=name, exact=True).click(timeout=_NOTICE_MS)
    except NotShown:
        pass


def _screenshot(page) -> str:
    from playwright.sync_api import Error

    path = config_dir() / "tiktok-error.png"
    try:
        page.screenshot(path=str(path))
    except Error:
        return ""
    return f"\nScreenshot: {path}"


def _form_is_open(page) -> bool:
    return urlparse(page.url).path.startswith("/tiktokstudio") and page.locator("input[type=file]").count() > 0


def _login_marker() -> Path:
    return profile_dir() / "reelpost-login"


def _first_line(exc: Exception) -> str:
    return (str(exc).strip().splitlines() or [type(exc).__name__])[0]
