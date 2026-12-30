# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

A Python command line tool that publishes one video as an Instagram Reel, a Facebook Page Reel and a YouTube Short,
and fills in the TikTok upload form for the user to post. `README.md` covers
app setup, login, every option and the platform limits.

## Commands

```bash
uv sync                                                        # install into .venv
uv run python -m unittest discover -s tests                    # all tests, no network
uv run python -m unittest tests.test_caption                   # one file
uv run python -m unittest discover -s tests -k youtube         # tests whose name matches
uv run reelpost check clip.mp4 --thumbnail cover.jpg           # local checks only
uv run reelpost publish clip.mp4 --dry-run                     # prints the plan, uploads nothing
uv run reelpost-mcp                                            # MCP server on stdio
```

- There is no linter or type checker.
- `publish` and `thumbnail` change public accounts, and `publish` posts publicly by default. `auth login`, `auth youtube`, `auth tiktok` and `accounts` contact
  Meta, Google or TikTok. Run these only when the user asks, and never add `--yes` on your own. `auth logout` deletes the saved login.

## Architecture

**Publish flow.** `cli.py` holds the parser and all commands. `assemble()` validates everything into a `Job` without contacting a platform. `cmd_publish`
then checks the logins and the Instagram quota, asks for confirmation, and calls `_upload()`: Facebook, Instagram, YouTube, TikTok, in that order. `_upload()`
catches only `ReelpostError`, so one platform's failure leaves the others running only if it is raised as that type.

**Platforms.** `facebook.py` and `instagram.py` share `GraphClient` and `upload_with_resume` in `graph.py`. `youtube.py` has its own resumable
upload and uses a plain `requests` session. Limits for all three are in `constants.py` and are applied by `media.py`.

**Instagram cover.** Meta downloads the cover itself, so `cover_host.py` serves a local image through a public `cloudflared` tunnel: your own when
`REELPOST_TUNNEL_HOSTNAME` and `REELPOST_TUNNEL_TOKEN` are set, a random `trycloudflare.com` address otherwise. `cmd_publish`
opens it before the first upload and closes it after the results are printed. `wait_until_reachable()` downloads the cover first, so a URL that does not work
stops every platform. The same server also offers the video, because Meta's upload server rejects some valid files with "Request processing failed" that Instagram
accepts when it downloads them. `publish_instagram()` tries that once, through `share_video`. Two tunnels on your own host name would split the requests, so
`_video_context()` reuses the open one. `stop_process()` uses `os.killpg` on POSIX and `terminate()` on Windows, where `killpg` does not exist.

**TikTok.** `tiktok.py` drives TikTok Studio in a visible Chrome with Playwright, in its own profile. The user clicks Post, and
`_wait_for_post()` watches for it. reelpost may only click it for `--tiktok-private-first`, where a listener in the page blocks the click unless the
visibility is "Only you". Never extend that to a post other people can see. `cmd_publish` opens the window before the first upload, so a missing
login stops every platform. The form is found by the page's `data-e2e` names and English labels.
With `--schedule` it sets the date and time, checks what the page shows, and the user clicks Schedule. The caption is pasted, because typing
Enter after a hashtag picks a suggestion. `test_tiktok.py` runs an
imitation of the form in hidden Chrome, so a change on TikTok's side does not fail the tests. It is not a default target.

**MCP server.** `mcp_server.py` has one tool per command and runs `python -m reelpost` in a child process, because commands print to stdout, which
carries the protocol. Its stdin must stay a closed pipe: on Windows `isatty()` is true for `DEVNULL`, which skips the refusal to publish without `--yes`.
`publish` writes to files in `jobs/` instead of pipes, so it can outlast the call (`WAIT_SECONDS`) and the server. `publish_status` reads them, and is the one tool without a command.

**Files from another machine.** `fetch.local_file()` runs `REELPOST_FETCH_COMMAND` for a video or cover that is not here. Every option that takes such a file must go through it.

**Settings.** `config.py` reads `~/.config/reelpost/config.json` (or `REELPOST_CONFIG_DIR`), then environment variables override it. The app
secret and the Google client secret are never saved. `GraphClient._redact` keeps the token out of Meta error messages.

**Change together.**
- A new setting: the `Settings` class, `_FILE_KEYS`, `load_settings()`, `_apply_env()`, and `cmd_login`, which rebuilds `Settings` field by field and
  silently drops any field it doesn't list.
- A new publish option: `_add_media_arguments`, `Job`, `assemble()`, `_upload()`, and the two plan outputs `_plan_payload` and `_print_plan`.
- A new command or option also goes in `mcp_server.py`. `test_mcp_server.py` fails when a tool and its command differ.

Tests replace the HTTP session with `ScriptedSession` in `tests/fakes.py`, which fails on any request that was not scripted. Tests that touch
settings must point `REELPOST_CONFIG_DIR` at a temporary folder, as the existing ones do.
