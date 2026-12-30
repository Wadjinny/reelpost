"""Get a file that is on another machine, with a command the owner chose."""

from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path, PurePosixPath

from reelpost.config import config_dir
from reelpost.errors import ReelpostError

KEEP_SECONDS = 24 * 60 * 60
TIMEOUT_SECONDS = 240


def local_file(path: str | Path) -> Path:
    """Return the path unchanged if it is here. Otherwise ask REELPOST_FETCH_COMMAND for it, if that is set.

    The command gets the path as its last argument and writes the file to stdout. The copy is kept for a
    day, so publishing after a dry run does not depend on the original still being there.
    """
    path = Path(path)
    command = os.environ.get("REELPOST_FETCH_COMMAND", "").strip()
    if not command or path.expanduser().exists():
        return path
    wanted = path.as_posix()
    root = config_dir() / "fetched"
    _forget_old(root)
    folder = root / hashlib.sha256(wanted.encode()).hexdigest()[:16]
    target = folder / PurePosixPath(wanted).name
    if target.is_file():
        return target
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = folder / f"partial-{os.getpid()}"
    try:
        with partial.open("wb") as handle:
            result = subprocess.run(
                [*shlex.split(command), wanted],
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.PIPE,
                timeout=TIMEOUT_SECONDS,
                check=False,
            )
        if result.returncode != 0 or partial.stat().st_size == 0:
            reason = result.stderr.decode("utf-8", "replace").strip()[-300:] or "The command returned nothing."
            raise ReelpostError(f"{wanted} is not on this machine and could not be fetched. {reason}")
        partial.replace(target)
    except subprocess.TimeoutExpired as exc:
        raise ReelpostError(f"Fetching {wanted} took more than {TIMEOUT_SECONDS} seconds.") from exc
    except OSError as exc:
        raise ReelpostError(f"Could not fetch {wanted}. {exc}") from exc
    finally:
        partial.unlink(missing_ok=True)
    return target


def _forget_old(root: Path) -> None:
    if not root.is_dir():
        return
    for folder in root.iterdir():
        try:
            if time.time() - folder.stat().st_mtime > KEEP_SECONDS:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            continue
