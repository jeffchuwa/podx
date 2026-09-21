"""The per-run session token that guards the local web interface.

Binding to 127.0.0.1 is not an access boundary: every process on the Mac can reach
the port, and so can any web page the user has open, through the browser. So each run
of `podx serve` mints a random token, and every API request has to carry it.

The token is written to `~/.config/podx/session.json` at mode 0600 so that a second
`podx serve` - which is what a second double-click of Podx.app does - can find the
running instance and open the browser with a URL that works.
"""

from __future__ import annotations

import json
import os
import secrets
import stat
from pathlib import Path

from . import config

TOKEN_BYTES = 32


def session_path() -> Path:
    return config.config_dir() / "session.json"


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def write(port: int, token: str) -> Path:
    """Record the running instance. Written 0600 because it holds the token."""
    path = session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, stat.S_IRWXU)  # 0700
    except OSError:
        pass
    payload = {"port": int(port), "token": token, "pid": os.getpid()}
    tmp = path.with_suffix(".json.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
        handle.write("\n")
    os.replace(tmp, path)
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # 0600
    except OSError:
        pass
    return path


def read() -> dict | None:
    """The recorded session, or None if there is no readable one."""
    try:
        data = json.loads(session_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    token = data.get("token")
    port = data.get("port")
    if not isinstance(token, str) or not token or not isinstance(port, int):
        return None
    return {"port": port, "token": token, "pid": data.get("pid")}


def token_for_port(port: int) -> str | None:
    """The token of the instance recorded on this port, if it is the one running."""
    data = read()
    if data and data["port"] == int(port):
        return data["token"]
    return None


def clear(port: int | None = None) -> None:
    """Remove the session file. With a port, only if it belongs to that instance."""
    if port is not None:
        data = read()
        if data is not None and data["port"] != int(port):
            return
    try:
        session_path().unlink()
    except OSError:
        pass
