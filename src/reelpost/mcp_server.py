"""MCP server that exposes every reelpost command as a tool, over stdio.

Each tool runs the real command line in a child process. Commands print to stdout,
which the stdio transport reserves for the protocol.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from reelpost.config import config_dir

INSTRUCTIONS = """Publishes one local video as an Instagram Reel, a Facebook Page Reel, a YouTube Short and a TikTok.

Start with auth_status. Before publishing, call publish with dry_run=true, show the user the plan, and
set yes=true only after they approve that plan. Posts are public by default. If publish fails for one
platform, the others may already be live: retry only the failed one with `to`.
If publish answers with running=true, it is still working: call publish_status with that job until it is
finished. Never call publish again for it, or the post is duplicated.
TikTok is only included when `to` names it. reelpost fills in the form in a Chrome window:
tell the user before calling publish that they have 30 minutes to check it and click Post there. With schedule, the button is Schedule.
With tiktok_private_first it posts by itself, visible only to the user, who makes it public in the phone app.
File paths are on the machine that runs this server. Use absolute paths. When the server is shared, it can
also take the path that the Google Drive tool get_drive_file_download_url returns.
App secrets are read from the server's environment or its .env file. Never ask the user for one in chat.
"""

server = MCPServer("reelpost", instructions=INSTRUCTIONS)

# Some clients give up on a call after 5 minutes, and a publish can take longer.
WAIT_SECONDS = 240
KEEP_JOBS_SECONDS = 7 * 24 * 60 * 60

_PROGRESS = re.compile(r" upload \d+%$")

Page = Annotated[str | None, Field(description="Page id or exact Page name, when several are available")]
LoginTimeout = Annotated[float, Field(description="Seconds to wait for the browser login", gt=0)]
Yes = Annotated[bool, Field(description="Set to true only after the user approved this exact change. Without it the command refuses.")]

Video = Annotated[str, Field(description="Absolute path of an .mp4 or .mov file on the server's machine")]
Description = Annotated[str | None, Field(description="Caption for Instagram, Facebook and TikTok, and the YouTube description")]
DescriptionFile = Annotated[str | None, Field(description="Text file to read the description from, instead of description")]
Tags = Annotated[list[str] | None, Field(description="Hashtags, with or without #")]
Thumbnail = Annotated[str | None, Field(description="Local JPEG, PNG or WebP cover")]
ThumbnailUrl = Annotated[str | None, Field(description="Public https JPEG cover, instead of thumbnail")]
ThumbOffset = Annotated[int | None, Field(description="Instagram cover frame in milliseconds, when there is no image")]
Title = Annotated[str | None, Field(description="Title for YouTube and Facebook. YouTube defaults to the first caption line.")]
Targets = Annotated[
    list[Literal["facebook", "instagram", "youtube", "tiktok"]] | None,
    Field(description="Platforms. Default: facebook, instagram and youtube."),
]
ReelsTabOnly = Annotated[bool, Field(description="Do not also share the Instagram Reel to the profile feed")]
Collaborators = Annotated[list[str] | None, Field(description="Up to 3 public Instagram usernames")]
PlaceId = Annotated[str | None, Field(description="Numeric Facebook Page id of a location to tag")]
Schedule = Annotated[
    str | None,
    Field(description="Facebook, YouTube and TikTok publish time, ISO 8601 with a UTC offset. Instagram cannot be scheduled."),
]
Privacy = Annotated[Literal["public", "unlisted", "private"], Field(description="YouTube privacy")]
TikTokVisibility = Annotated[Literal["everyone", "friends", "only-you"], Field(description="Who can see the TikTok post")]
TikTokPrivateFirst = Annotated[
    bool,
    Field(description="Post on TikTok without the user's click, visible only to them. They make it public in the phone app."),
]
AiGenerated = Annotated[bool, Field(description="Mark the Reel as AI-generated")]


@server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def auth_status(ctx: Context) -> dict[str, Any]:
    """Show the saved Meta, YouTube and TikTok logins, without tokens. Contacts nobody."""
    return await _run(ctx, ["auth", "status", "--json"])


@server.tool(annotations=ToolAnnotations(destructive_hint=False, open_world_hint=True))
async def auth_login(ctx: Context, page: Page = None, timeout: LoginTimeout = 180) -> dict[str, Any]:
    """Sign in with Facebook and save a Page. Opens a browser on the server's machine, where the user must approve.

    Needs REELPOST_APP_ID and REELPOST_APP_SECRET in the server's environment.
    """
    return await _run(ctx, ["auth", "login", *_options(page=page, timeout=timeout)])


@server.tool(annotations=ToolAnnotations(destructive_hint=False, open_world_hint=True))
async def auth_youtube(ctx: Context, timeout: LoginTimeout = 180) -> dict[str, Any]:
    """Sign in with Google and save a YouTube channel. Opens a browser on the server's machine, where the user must approve.

    Needs REELPOST_YOUTUBE_CLIENT_ID and REELPOST_YOUTUBE_CLIENT_SECRET in the server's environment.
    """
    return await _run(ctx, ["auth", "youtube", *_options(timeout=timeout)])


@server.tool(annotations=ToolAnnotations(destructive_hint=False, open_world_hint=True))
async def auth_tiktok(ctx: Context, timeout: LoginTimeout = 300) -> dict[str, Any]:
    """Log in to TikTok. Opens a separate Chrome window on the server's machine, where the user must log in."""
    return await _run(ctx, ["auth", "tiktok", *_options(timeout=timeout)])


@server.tool(annotations=ToolAnnotations(destructive_hint=True, open_world_hint=False))
async def auth_logout(
    ctx: Context,
    youtube: Annotated[bool, Field(description="Remove only the YouTube login")] = False,
    tiktok: Annotated[bool, Field(description="Remove only the TikTok login")] = False,
) -> dict[str, Any]:
    """Delete the saved login, Meta, YouTube and TikTok together by default. Call it only when the user asks to log out."""
    return await _run(ctx, ["auth", "logout", *_options(youtube=youtube, tiktok=tiktok)])


@server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
async def accounts(ctx: Context, page: Page = None) -> dict[str, Any]:
    """List the Facebook Pages, linked Instagram accounts and YouTube channel available to publish to."""
    return await _run(ctx, ["accounts", "--json", *_options(page=page)])


@server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def check(
    ctx: Context,
    video: Video,
    description: Description = None,
    description_file: DescriptionFile = None,
    tags: Tags = None,
    thumbnail: Thumbnail = None,
    thumbnail_url: ThumbnailUrl = None,
    thumb_offset_ms: ThumbOffset = None,
    title: Title = None,
    to: Targets = None,
    page: Page = None,
    reels_tab_only: ReelsTabOnly = False,
    collaborators: Collaborators = None,
    place_id: PlaceId = None,
    schedule: Schedule = None,
    privacy: Privacy = "public",
    tiktok_visibility: TikTokVisibility = "everyone",
    tiktok_private_first: TikTokPrivateFirst = False,
    ai_generated: AiGenerated = False,
) -> dict[str, Any]:
    """Check a video, cover and caption against each platform's limits. Local only, uploads nothing."""
    options = _options(
        description=description,
        description_file=description_file,
        tags=tags,
        thumbnail=thumbnail,
        thumbnail_url=thumbnail_url,
        thumb_offset_ms=thumb_offset_ms,
        title=title,
        to=to,
        page=page,
        reels_tab_only=reels_tab_only,
        collaborators=collaborators,
        place_id=place_id,
        schedule=schedule,
        privacy=privacy,
        tiktok_visibility=tiktok_visibility,
        tiktok_private_first=tiktok_private_first,
        ai_generated=ai_generated,
    )
    return await _run(ctx, ["check", "--json", *options, "--", video])


@server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=False, open_world_hint=True))
async def publish(
    ctx: Context,
    video: Video,
    description: Description = None,
    description_file: DescriptionFile = None,
    tags: Tags = None,
    thumbnail: Thumbnail = None,
    thumbnail_url: ThumbnailUrl = None,
    thumb_offset_ms: ThumbOffset = None,
    title: Title = None,
    to: Targets = None,
    page: Page = None,
    reels_tab_only: ReelsTabOnly = False,
    collaborators: Collaborators = None,
    place_id: PlaceId = None,
    schedule: Schedule = None,
    privacy: Privacy = "public",
    tiktok_visibility: TikTokVisibility = "everyone",
    tiktok_private_first: TikTokPrivateFirst = False,
    ai_generated: AiGenerated = False,
    dry_run: Annotated[bool, Field(description="Return the plan and upload nothing")] = False,
    yes: Yes = False,
    timeout: Annotated[float, Field(description="Seconds to wait for each processing step", gt=0)] = 600,
) -> dict[str, Any]:
    """Upload the Reel to the user's public accounts. After 4 minutes it answers running=true: see publish_status.

    An error can mean that only some platforms failed. Read the results before retrying, or a post is duplicated.
    """
    options = _options(
        description=description,
        description_file=description_file,
        tags=tags,
        thumbnail=thumbnail,
        thumbnail_url=thumbnail_url,
        thumb_offset_ms=thumb_offset_ms,
        title=title,
        to=to,
        page=page,
        reels_tab_only=reels_tab_only,
        collaborators=collaborators,
        place_id=place_id,
        schedule=schedule,
        privacy=privacy,
        tiktok_visibility=tiktok_visibility,
        tiktok_private_first=tiktok_private_first,
        ai_generated=ai_generated,
        dry_run=dry_run,
        yes=yes,
        timeout=timeout,
    )
    argv = ["publish", "--json", *options, "--", video]
    return await (_run(ctx, argv) if dry_run else _publish(ctx, argv))


@server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def publish_status(
    ctx: Context, job: Annotated[str, Field(description="The job that publish returned", pattern=r"^[0-9a-f]{32}$")]
) -> dict[str, Any]:
    """Wait up to 4 minutes for a publish that was still running, and return its results."""
    folder = _jobs() / job
    if not folder.is_dir():
        raise ToolError("There is no publish with this job. Jobs are forgotten after a week.")
    return await _follow_job(ctx, folder)


@server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=True, open_world_hint=True))
async def thumbnail(
    ctx: Context,
    video_id: Annotated[str, Field(description="Numeric Facebook video id, or 11-character YouTube video id")],
    thumbnail: Annotated[str, Field(description="Local JPEG, PNG or WebP cover")],
    to: Annotated[Literal["facebook", "youtube"], Field(description="Where the video was published")] = "facebook",
    page: Page = None,
    yes: Yes = False,
) -> dict[str, Any]:
    """Replace the cover of a video that is already on Facebook or YouTube."""
    options = _options(thumbnail=thumbnail, to=to, page=page, yes=yes)
    return await _run(ctx, ["thumbnail", *options, "--", video_id])


def _options(**values: Any) -> list[str]:
    options: list[str] = []
    for name, value in values.items():
        flag = "--" + name.replace("_", "-")
        if value is None or value is False:
            continue
        if value is True:
            options.append(flag)
            continue
        # --flag=value keeps a value that starts with a dash from being read as an option.
        options.extend(f"{flag}={item}" for item in (value if isinstance(value, list) else [value]))
    return options


async def _run(ctx: Context, argv: list[str]) -> dict[str, Any]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "reelpost",
        *argv,
        # A closed pipe, not DEVNULL: on Windows, isatty() is true for NUL, and the CLI would
        # treat it as a terminal and skip its refusal to publish without --yes.
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"},
    )
    try:
        process.stdin.close()
        stdout, log = await asyncio.gather(process.stdout.read(), _follow(ctx, process.stderr))
        code = await process.wait()
    finally:
        if process.returncode is None:
            _stop(process)
    text = stdout.decode("utf-8", "replace").strip()
    if code != 0:
        raise ToolError("\n".join(part for part in (text, *log) if part) or f"reelpost exited with status {code}")
    try:
        result = json.loads(text)
    except ValueError:
        result = text
    return {"result": result, "log": log}


def _jobs() -> Path:
    return config_dir() / "jobs"


async def _publish(ctx: Context, argv: list[str]) -> dict[str, Any]:
    """Run publish with its output in files, so it can outlast both this call and this server."""
    root = _jobs()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    for old in root.iterdir():
        if time.time() - old.stat().st_mtime > KEEP_JOBS_SECONDS:
            shutil.rmtree(old, ignore_errors=True)
    folder = root / uuid.uuid4().hex
    folder.mkdir(mode=0o700)
    with (folder / "result").open("wb") as result, (folder / "log").open("wb") as log:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "reelpost",
            *argv,
            stdin=subprocess.PIPE,  # Not DEVNULL, see _run.
            stdout=result,
            stderr=log,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"},
            start_new_session=True,
        )
    process.stdin.close()
    try:
        return await _follow_job(ctx, folder, process)
    except asyncio.CancelledError:
        if process.returncode is None:
            _stop(process)
        raise


async def _follow_job(ctx: Context, folder: Path, process=None) -> dict[str, Any]:
    deadline = time.monotonic() + WAIT_SECONDS
    reported = 0
    while True:
        ended = process is not None and process.returncode is not None
        text = (folder / "result").read_text(encoding="utf-8", errors="replace").strip()
        lines = [line.strip() for line in (folder / "log").read_text(encoding="utf-8", errors="replace").splitlines()]
        lines = [line for line in lines if line]
        for reported, line in enumerate(lines[reported:], reported + 1):
            await ctx.report_progress(reported, message=line)
        log = [line for line in lines if not _PROGRESS.search(line)]
        try:
            result = json.loads(text)
        except ValueError:
            result = None
        # Without the process, its last output tells: the results as JSON, or the reason it stopped.
        if process is None:
            stopped = any(line == "cancelled" or line.startswith(("error: ", "Traceback ")) for line in log)
            ended = result is not None or stopped
            failed = result is None or any("error" in item for item in result.values())
        else:
            failed = result is None or process.returncode != 0
        if ended and failed:
            raise ToolError("\n".join(part for part in (text, *log) if part) or "reelpost stopped without a result")
        if ended:
            return {"result": result, "log": log}
        if time.monotonic() >= deadline:
            return {"running": True, "job": folder.name, "log": log}
        await asyncio.sleep(0.3)


async def _follow(ctx: Context, stream: asyncio.StreamReader) -> list[str]:
    """Report each stderr line as progress, and return the lines worth keeping."""
    lines: list[str] = []
    count = 0
    while raw := await stream.readline():
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        count += 1
        await ctx.report_progress(count, message=line)
        if not _PROGRESS.search(line):
            lines.append(line)
    return lines


def _stop(process: asyncio.subprocess.Process) -> None:
    """Stop a cancelled command together with the cloudflared tunnel it may have opened."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
        return
    try:
        # The CLI turns this into KeyboardInterrupt, which closes the tunnel.
        process.send_signal(signal.SIGINT)
    except ProcessLookupError:
        return


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
