"""A machine-readable event stream, for front ends that drive podx as a subprocess.

With `--json`, the commands that do work emit one JSON object per line on stdout
instead of human prose, so a GUI can show progress without scraping text:

    {"event": "episode", "track_id": 1, "title": "...", "show": "..."}
    {"event": "log",     "message": "Exported 71 paragraphs..."}
    {"event": "waiting", "seconds_left": 170}
    {"event": "output",  "kind": "transcript", "path": "/...", "name": "transcript.md"}
    {"event": "done"}
    {"event": "error",   "message": "...", "code": 3}

Every line is flushed as it is written, so the reader sees progress live. `error` and
`done` are terminal: exactly one of them ends the stream.
"""

from __future__ import annotations

import json
import sys


class Emitter:
    """Writes newline-delimited JSON events, or nothing at all when disabled."""

    def __init__(self, stream=None, enabled: bool = True):
        self.stream = stream if stream is not None else sys.stdout
        self.enabled = enabled

    def emit(self, event: str, **fields) -> None:
        if not self.enabled:
            return
        payload = {"event": event}
        payload.update(fields)
        self.stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.stream.flush()

    # -- the individual events --------------------------------------------

    def log(self, message: str) -> None:
        for line in str(message).splitlines() or [""]:
            self.emit("log", message=line)

    def episode(self, episode) -> None:
        self.emit(
            "episode",
            track_id=episode.track_id,
            title=episode.title,
            show=episode.show_title,
            author=episode.author or episode.show_author,
            published=(
                episode.pub_date.strftime("%Y-%m-%d") if episode.pub_date else None
            ),
            link=episode.url,
        )

    def waiting(self, seconds_left) -> None:
        value = None if seconds_left is None else max(0, int(seconds_left))
        self.emit("waiting", seconds_left=value)

    def output(self, kind: str, path) -> None:
        from pathlib import Path

        p = Path(path)
        self.emit("output", kind=kind, path=str(p), name=p.name)

    def done(self) -> None:
        self.emit("done")

    def error(self, message: str, code: int = 1) -> None:
        self.emit("error", message=message, code=code)
