"""When an episode has no cached transcript: open it in Podcasts and poll for the TTML."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from . import EXIT_TIMEOUT, PodxError
from .library import Episode, glob_ttml

DEFAULT_WAIT = 180
POLL_INTERVAL = 2.0
SETTLE_SECONDS = 1.0
COUNTDOWN_EVERY = 10.0  # log the remaining time every 10s so the UI can count down

# The web UI looks for this prefix to show its "waiting for the transcript" banner.
WAITING_MARKER = "Waiting for the transcript"


def _stderr(message: str) -> None:
    print(message, file=sys.stderr)


def open_in_podcasts(url: str) -> bool:
    """Ask Podcasts to jump to this episode. Returns whether the request was made."""
    if not url:
        return False
    try:
        proc = subprocess.run(
            ["open", url], capture_output=True, text=True, timeout=20
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def wait_for_ttml(
    episode: Episode,
    seconds: int = DEFAULT_WAIT,
    poll: float = POLL_INTERVAL,
    settle: float = SETTLE_SECONDS,
    opener=open_in_podcasts,
    sleeper=time.sleep,
    clock=time.monotonic,
    log=_stderr,
    on_tick=None,
) -> Path:
    """Open the episode and wait for its cache to appear. Times out with exit code 2.

    With `--wait 0` nothing is opened and nothing is waited for; it fails immediately.
    """
    if seconds <= 0:
        raise PodxError(
            "This episode has no local transcript yet. Open its Transcript panel in the "
            "Podcasts app, then run this again.",
            EXIT_TIMEOUT,
        )

    # This has to be a podcasts:// URL. `open` hands an https:// one to the default
    # browser instead of the Podcasts app.
    url = episode.app_url
    log(f"Opening in the Podcasts app: {url}")
    opened = opener(url)
    if not opened:
        log(f"Could not open the Podcasts app. Open this episode by hand: {url}")
    log(
        "In the Podcasts app:\n"
        "  1. Play this episode (you can pause again straight away).\n"
        "  2. Click the Transcript icon (the speech bubble) at the right of the play bar.\n"
        "Opening that panel makes the app write the transcript to its local cache, which "
        f"podx detects automatically. Waiting up to {seconds} seconds..."
    )

    def tick(remaining) -> None:
        if on_tick is not None:
            on_tick(remaining)

    start = clock()
    deadline = start + seconds
    next_countdown = start + COUNTDOWN_EVERY
    tick(seconds)
    while True:
        found = episode.find_ttml() or glob_ttml(episode.track_id)
        if found is not None:
            sleeper(settle)  # let the write finish so we do not read half a file
            tick(None)  # no longer waiting
            log(f"Found the cached transcript: {found}")
            return found
        now = clock()
        if now >= deadline:
            break
        remaining = int(deadline - now)
        tick(remaining)
        if now >= next_countdown:
            log(f"{WAITING_MARKER}... {remaining} seconds left")
            next_countdown = now + COUNTDOWN_EVERY
        sleeper(min(poll, max(0.0, deadline - clock())))

    tick(None)
    raise PodxError(
        f"No transcript cache appeared within {seconds} seconds. Open the Transcript "
        "panel in the Podcasts app, then try again.",
        EXIT_TIMEOUT,
    )
