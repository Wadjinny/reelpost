# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

A Python command line tool that publishes one video as an Instagram Reel, a Facebook Page Reel and a YouTube Short. `README.md` covers
app setup, login, every option and the platform limits.

## Commands

```bash
uv sync                                                        # install into .venv
uv run python -m unittest discover -s tests                    # all tests, no network
uv run python -m unittest tests.test_caption                   # one file
uv run python -m unittest discover -s tests -k youtube         # tests whose name matches
uv run reelpost check clip.mp4 --thumbnail cover.jpg           # local checks only
uv run reelpost publish clip.mp4 --dry-run                     # prints the plan, uploads nothing
```

- There is no linter or type checker.
- `publish` and `thumbnail` change public accounts, and `publish` posts publicly by default. `auth login`, `auth youtube` and `accounts` contact
  Meta or Google. Run these only when the user asks, and never add `--yes` on your own. `auth logout` deletes the saved login.
- Two tests fail for reasons outside the code: `test_schedule_allows_youtube_and_rejects_instagram` has a fixed date (2026-10-29) that has passed,
  and `test_config_file_is_private_and_env_wins` checks Unix file permissions, so it fails on Windows.

## Architecture

**Publish flow.** `cli.py` holds the parser and all commands. `assemble()` validates everything into a `Job` without contacting a platform. `cmd_publish`
then checks the logins and the Instagram quota, asks for confirmation, and calls `_upload()`: Facebook, Instagram, YouTube, in that order. `_upload()`
catches only `ReelpostError`, so one platform's failure leaves the others running only if it is raised as that type.

**Platforms.** `facebook.py` and `instagram.py` share `GraphClient` and `upload_with_resume` in `graph.py`. `youtube.py` has its own resumable
upload and uses a plain `requests` session. Limits for all three are in `constants.py` and are applied by `media.py`.

**Instagram cover.** Meta downloads the cover itself, so `cover_host.py` serves a local image through a temporary public `cloudflared` tunnel. `stop_process()`
there uses `os.killpg`, which does not exist on Windows: closing the tunnel raises an uncaught error after the Instagram upload, before YouTube runs.

**Settings.** `config.py` reads `~/.config/reelpost/config.json` (or `REELPOST_CONFIG_DIR`), then environment variables override it. The app
secret and the Google client secret are never saved. `GraphClient._redact` keeps the token out of Meta error messages.

**Change together.**
- A new setting: the `Settings` class, `_FILE_KEYS`, `load_settings()`, `_apply_env()`, and `cmd_login`, which rebuilds `Settings` field by field and
  silently drops any field it doesn't list.
- A new publish option: `_add_media_arguments`, `Job`, `assemble()`, `_upload()`, and the two plan outputs `_plan_payload` and `_print_plan`.

Tests replace the HTTP session with `ScriptedSession` in `tests/fakes.py`, which fails on any request that was not scripted. Tests that touch
settings must point `REELPOST_CONFIG_DIR` at a temporary folder, as the existing ones do.
