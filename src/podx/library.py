"""Read Apple Podcasts' MTLibrary.sqlite: parse links, look up episodes, locate TTML.

The database is opened strictly read-only. podx never writes to it and never touches
the app's cache directory.
"""

from __future__ import annotations

import contextlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import PodxError

# Core Data's reference date: the offset of 2001-01-01 UTC from the Unix epoch
COREDATA_EPOCH_OFFSET = 978307200

GROUP_CONTAINER_NAME = "243LU875E5.groups.com.apple.podcasts"

_ILLEGAL_FILENAME_CHARS = r'/:?*"<>|'
_FILENAME_MAX = 80


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

def group_container() -> Path:
    return Path.home() / "Library" / "Group Containers" / GROUP_CONTAINER_NAME


def db_path() -> Path:
    return group_container() / "Documents" / "MTLibrary.sqlite"


def ttml_cache_root() -> Path:
    return group_container() / "Library" / "Cache" / "Assets" / "TTML"


# --------------------------------------------------------------------------
# Pure helpers: link parsing, timestamps, filename cleanup
# --------------------------------------------------------------------------

def parse_track_id(text: str) -> int | None:
    """Pull a trackId out of an Apple Podcasts link or a bare number. None if absent."""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)

    # urlsplit handles both podcasts:// and https://. Try the i= query parameter first.
    try:
        parts = urllib.parse.urlsplit(s)
    except ValueError:
        return None
    if parts.query:
        qs = urllib.parse.parse_qs(parts.query, keep_blank_values=False)
        for key in ("i", "I"):
            for value in qs.get(key, []):
                if value.isdigit():
                    return int(value)
    # The fragment can carry i= too, rarely.
    if parts.fragment:
        qs = urllib.parse.parse_qs(parts.fragment, keep_blank_values=False)
        for value in qs.get("i", []):
            if value.isdigit():
                return int(value)
    # Last resort: regex for i=<digits>
    m = re.search(r"[?&#]i=(\d+)", s)
    if m:
        return int(m.group(1))
    return None


def parse_collection_id(text: str) -> int | None:
    """Pull /id<collectionId> out of a link."""
    if not text:
        return None
    m = re.search(r"/id(\d+)", str(text))
    return int(m.group(1)) if m else None


def coredata_to_datetime(value) -> datetime | None:
    """A Core Data timestamp (seconds since 2001-01-01 UTC) as a local datetime."""
    if value is None:
        return None
    try:
        unix = float(value) + COREDATA_EPOCH_OFFSET
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(unix, tz=timezone.utc).astimezone()


def format_duration(seconds) -> str:
    """Seconds as `MM:SS` or `H:MM:SS`."""
    if seconds is None:
        return ""
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return ""
    if total < 0:
        total = 0
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def sanitize_filename(name: str, max_length: int = _FILENAME_MAX) -> str:
    """Drop / : ? * " < > | and control characters, collapse whitespace, truncate."""
    if not name:
        return "untitled"
    cleaned_chars = []
    for ch in name:
        if ch in _ILLEGAL_FILENAME_CHARS or ch == "\\" or ord(ch) < 32:
            cleaned_chars.append(" ")
        else:
            cleaned_chars.append(ch)
    cleaned = re.sub(r"\s+", " ", "".join(cleaned_chars)).strip()
    cleaned = cleaned.strip(". ")
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip()
    return cleaned or "untitled"


def episode_url(clean_url: str | None, collection_id, track_id) -> str:
    """Build the Apple Podcasts link for this episode."""
    base = (clean_url or "").strip()
    if not base and collection_id:
        base = f"https://podcasts.apple.com/us/podcast/id{collection_id}"
    if not base:
        return ""
    if not track_id:
        return base
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}i={track_id}"


def to_podcasts_scheme(url: str) -> str:
    """Rewrite an https:// link as podcasts://.

    `open "https://podcasts.apple.com/..."` goes to the default browser rather than the
    Podcasts app. Only `podcasts://` jumps straight to the episode in the app.
    """
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("podcasts://"):
        return url
    for prefix in ("https://", "http://"):
        if url.startswith(prefix):
            return "podcasts://" + url[len(prefix) :]
    return url


def east_asian_width(text: str) -> int:
    """Terminal display width of a string (East Asian full-width characters count as 2)."""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text or "")


def pad_display(text: str, width: int) -> str:
    """Left-align to a display width, truncating with an ellipsis when too long."""
    text = text or ""
    current = east_asian_width(text)
    if current <= width:
        return text + " " * (width - current)
    out = ""
    used = 0
    for ch in text:
        w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if used + w > width - 1:
            break
        out += ch
        used += w
    return out + "…" + " " * max(0, width - used - 1)


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass
class Episode:
    track_id: int
    title: str
    author: str = ""
    description: str = ""
    pub_date: datetime | None = None
    duration: float | None = None
    last_played: datetime | None = None
    show_title: str = ""
    show_author: str = ""
    collection_id: int | None = None
    clean_url: str = ""
    transcript_identifiers: list[str] = field(default_factory=list)

    @property
    def url(self) -> str:
        return episode_url(self.clean_url, self.collection_id, self.track_id)

    @property
    def app_url(self) -> str:
        """The link `open` uses to raise the Podcasts app: podcasts://, not https://."""
        return to_podcasts_scheme(self.url)

    @property
    def output_dirname(self) -> str:
        show = sanitize_filename(self.show_title or "Unknown Show")
        title = sanitize_filename(self.title or str(self.track_id))
        return f"{show} - {title}"

    def candidate_ttml_paths(self) -> list[Path]:
        """Candidate absolute TTML paths, in priority order, deduplicated."""
        root = ttml_cache_root()
        out: list[Path] = []
        seen: set[str] = set()
        for ident in self.transcript_identifiers:
            if not ident:
                continue
            path = root / f"{ident}-{self.track_id}.ttml"
            key = str(path)
            if key not in seen:
                seen.add(key)
                out.append(path)
        return out

    def find_ttml(self) -> Path | None:
        for path in self.candidate_ttml_paths():
            if path.is_file():
                return path
        return glob_ttml(self.track_id)


# Read the trackId out of a cache filename: transcript_<id>.ttml-<id>.ttml
_TTML_NAME_RE = re.compile(r"^transcript_(\d+)\.ttml-(\d+)\.ttml$")


def track_id_from_ttml_name(name: str) -> int | None:
    """Parse the trackId out of a TTML cache filename. None if it does not match."""
    m = _TTML_NAME_RE.match(str(name or "").strip())
    if not m or m.group(1) != m.group(2):
        return None
    return int(m.group(1))


def cached_track_ids(root: Path | None = None) -> set[int]:
    """Walk the cache directory once and return every trackId with a local TTML.

    Calling `glob_ttml` per episode redoes a six-level glob for every uncached episode,
    which takes tens of seconds across a few hundred episodes. This walks the tree once.
    """
    base = Path(root) if root is not None else ttml_cache_root()
    if not base.is_dir():
        return set()
    found: set[int] = set()
    for path in base.glob("*/v4/*/*/*/*/transcript_*.ttml-*.ttml"):
        track_id = track_id_from_ttml_name(path.name)
        if track_id is not None:
            found.add(track_id)
    return found


def glob_ttml(track_id: int) -> Path | None:
    """Glob the cache for this episode's TTML, taking the most recently modified."""
    root = ttml_cache_root()
    if not root.is_dir():
        return None
    pattern = f"*/v4/*/*/*/*/transcript_{track_id}.ttml-{track_id}.ttml"
    matches = [p for p in root.glob(pattern) if p.is_file()]
    if not matches:
        return None
    return max(matches, key=lambda p: p.stat().st_mtime)


# --------------------------------------------------------------------------
# Database connections
# --------------------------------------------------------------------------

_TEMP_COPY_DIR: str | None = None

# --------------------------------------------------------------------------
# Permission pre-flight, before opening the database
#
# The Podcasts group container is protected by macOS privacy controls (TCC). Running
# from a terminal usually works because the terminal already has Full Disk Access, but
# a launcher app is a different identity, so macOS puts up a consent dialog. If nobody
# answers it (the screen is locked, or the app is in the background), the open() call
# blocks forever and the job just sits at "running" with no log output. So probe first,
# in a subprocess, with a timeout.
# --------------------------------------------------------------------------

# Long enough for a first-run consent dialog to appear and be answered. Killing the
# reader while the dialog is still up can leave macOS recording the request as denied.
DB_ACCESS_TIMEOUT = 60.0
_db_access_ok: bool | None = None
# What the last failed check actually saw: a timeout and an outright refusal need
# different fixes, so the error message must not collapse them into one.
_db_access_detail = ""

PERMISSION_HINT = (
    "Could not read the Apple Podcasts library ({detail}). Check these in order. "
    "1) Is the Mac locked? macOS cannot show the consent dialog on a locked screen, so "
    "unlock it and try again. "
    "2) Is there a permission dialog waiting on screen? Click Allow. "
    "3) Open System Settings > Privacy & Security > Full Disk Access, add the app you "
    "launched podx from (Terminal, or Podx.app), turn it on, and restart podx."
)


def check_db_access(timeout: float = DB_ACCESS_TIMEOUT, force: bool = False) -> bool:
    """Try to open the database in a subprocess with a timeout. Cached for the process."""
    global _db_access_ok, _db_access_detail
    # Only success is cached. A failure may just mean the screen was locked or the
    # dialog was not answered yet, and unlocking has to recover on its own.
    if _db_access_ok and not force:
        return True

    path = db_path()
    if not path.exists():
        return False

    # Before asking SQLite, open the files with a raw open() so a failure reports the
    # real errno (EPERM = macOS privacy refusal; ENOENT etc. = something else entirely).
    # SQLite on its own only ever says "unable to open database file".
    code = (
        "import os,sqlite3,sys,urllib.parse;"
        "p=urllib.parse.unquote(sys.argv[1]);"
        "[os.close(os.open(f,os.O_RDONLY)) for f in (p,p+'-wal',p+'-shm') if os.path.lexists(f)];"
        "c=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True);"
        "c.execute('SELECT 1 FROM ZMTEPISODE LIMIT 1').fetchone();"
        "print('ok')"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code, urllib.parse.quote(str(path))],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        ok = proc.returncode == 0 and "ok" in proc.stdout
        if not ok:
            lines = (proc.stderr or proc.stdout or "").strip().splitlines()
            _db_access_detail = f"refused immediately: {lines[-1] if lines else 'exit ' + str(proc.returncode)}"
    except subprocess.TimeoutExpired:
        # A timeout means a consent dialog or the lock screen blocked open()
        ok = False
        _db_access_detail = f"no answer within {timeout:g}s"
    except OSError as exc:
        ok = False
        _db_access_detail = f"could not start the check: {exc}"
    if ok:
        _db_access_ok = True
    return ok


def ensure_db_access() -> None:
    """Fail with instructions rather than let the caller hang inside open()."""
    if not check_db_access():
        raise PodxError(PERMISSION_HINT.format(detail=_db_access_detail or "access refused"))


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the database read-only. Retries a lock 3 times, then copies it to a temp dir."""
    is_default = path is None
    path = Path(path) if path else db_path()
    if not path.exists():
        raise PodxError(
            "Could not find the Apple Podcasts library. Make sure the Podcasts app is "
            "installed on this Mac and has been opened at least once."
        )
    # Only pre-flight the real Podcasts library; a temp database used by the tests is
    # not privacy-protected. Without this check sqlite hangs forever inside open() when
    # permission has not been granted, and the job sits at "running" with no log.
    if is_default:
        ensure_db_access()
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            conn = sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            conn.execute("SELECT 1 FROM ZMTEPISODE LIMIT 1").fetchone()
            return conn
        except sqlite3.Error as exc:  # noqa: PERF203
            last_error = exc
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                break
            if attempt < 2:
                time.sleep(0.5)
    # Last resort: copy .sqlite / -wal / -shm to a temp directory
    try:
        return _connect_via_copy(path)
    except Exception:
        raise PodxError(
            f"Could not open the Apple Podcasts library ({last_error}). Quit the "
            "Podcasts app and try again."
        ) from last_error


def _connect_via_copy(path: Path) -> sqlite3.Connection:
    global _TEMP_COPY_DIR
    if _TEMP_COPY_DIR is None:
        _TEMP_COPY_DIR = tempfile.mkdtemp(prefix="podx-db-")
    target = Path(_TEMP_COPY_DIR) / path.name
    if not target.exists():
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(path) + suffix)
            if src.exists():
                shutil.copy2(src, Path(str(target) + suffix))
    conn = sqlite3.connect(f"file:{urllib.parse.quote(str(target))}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("SELECT 1 FROM ZMTEPISODE LIMIT 1").fetchone()
    return conn


# --------------------------------------------------------------------------
# Queries
# --------------------------------------------------------------------------

# Columns we read, as (table alias, column, result alias).
# Apple renames/drops columns between Podcasts releases (e.g. ZITEMDESCRIPTIONWITHOUTHTML
# disappeared in the September 2026 update), so the SELECT is built from the live schema:
# a missing optional column becomes NULL instead of failing the whole query.
_EPISODE_COLUMNS = [
    ("e", "ZSTORETRACKID", "track_id"),
    ("e", "ZTITLE", "title"),
    ("e", "ZAUTHOR", "author"),
    ("e", ("ZITEMDESCRIPTIONWITHOUTHTML", "ZITEMDESCRIPTION"), "description"),
    ("e", "ZPUBDATE", "pub_date"),
    ("e", "ZDURATION", "duration"),
    ("e", "ZLASTDATEPLAYED", "last_played"),
    ("e", "ZTRANSCRIPTIDENTIFIER", "t1"),
    ("e", "ZFREETRANSCRIPTIDENTIFIER", "t2"),
    ("e", "ZENTITLEDTRANSCRIPTIDENTIFIER", "t3"),
    ("p", "ZTITLE", "show_title"),
    ("p", "ZAUTHOR", "show_author"),
    ("p", "ZSTORECOLLECTIONID", "collection_id"),
    ("p", "ZSTORECLEANURL", "clean_url"),
]
# Without these the tool cannot work at all, so fail loudly with the column name.
_REQUIRED = {("e", "ZSTORETRACKID"), ("e", "ZTITLE")}

def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _episode_select(conn: sqlite3.Connection) -> str:
    """SELECT … FROM episodes JOIN podcasts, adapted to the columns this database has."""
    have = {"e": _table_columns(conn, "ZMTEPISODE"), "p": _table_columns(conn, "ZMTPODCAST")}
    parts = []
    for alias, names, as_name in _EPISODE_COLUMNS:
        candidates = names if isinstance(names, tuple) else (names,)
        found = next((c for c in candidates if c in have[alias]), None)
        if found is None:
            if (alias, candidates[0]) in _REQUIRED:
                raise PodxError(
                    f"The Apple Podcasts database no longer has the column {candidates[0]}; "
                    "Podcasts was probably updated. podx needs a code update to match."
                )
            parts.append(f"NULL AS {as_name}")
        else:
            parts.append(f"{alias}.{found} AS {as_name}")
    if "ZPODCASTUUID" in have["e"] and "ZUUID" in have["p"]:
        join = "LEFT JOIN ZMTPODCAST p ON p.ZUUID = e.ZPODCASTUUID"
    elif "ZPODCAST" in have["e"]:
        join = "LEFT JOIN ZMTPODCAST p ON p.Z_PK = e.ZPODCAST"
    else:
        join = "LEFT JOIN ZMTPODCAST p ON 0"
    return "SELECT " + ",\n       ".join(parts) + "\nFROM ZMTEPISODE e\n" + join + "\n"


def _row_to_episode(row: sqlite3.Row) -> Episode:
    return Episode(
        track_id=row["track_id"],
        title=row["title"] or "",
        author=row["author"] or "",
        description=row["description"] or "",
        pub_date=coredata_to_datetime(row["pub_date"]),
        duration=row["duration"],
        last_played=coredata_to_datetime(row["last_played"]),
        show_title=row["show_title"] or "",
        show_author=row["show_author"] or "",
        collection_id=row["collection_id"],
        clean_url=row["clean_url"] or "",
        transcript_identifiers=[row["t1"], row["t2"], row["t3"]],
    )


def get_episode(conn: sqlite3.Connection, track_id: int) -> Episode | None:
    row = conn.execute(
        _episode_select(conn) + " WHERE e.ZSTORETRACKID = ? LIMIT 1", (track_id,)
    ).fetchone()
    return _row_to_episode(row) if row else None


def search_episodes(conn: sqlite3.Connection, keyword: str, limit: int = 50) -> list[Episode]:
    like = f"%{keyword}%"
    rows = conn.execute(
        _episode_select(conn)
        + """ WHERE e.ZTITLE LIKE ? AND e.ZSTORETRACKID IS NOT NULL
              ORDER BY last_played IS NULL, last_played DESC
              LIMIT ?""",
        (like, limit),
    ).fetchall()
    return [_row_to_episode(r) for r in rows]


def list_episodes(
    conn: sqlite3.Connection, limit: int = 50, search: str | None = None
) -> list[Episode]:
    sql = _episode_select(conn) + " WHERE e.ZSTORETRACKID IS NOT NULL"
    params: list = []
    if search:
        sql += " AND (e.ZTITLE LIKE ? OR p.ZTITLE LIKE ?)"
        like = f"%{search}%"
        params += [like, like]
    sql += " ORDER BY last_played IS NULL, last_played DESC"
    if limit and limit > 0:
        sql += " LIMIT ?"
        params.append(limit)
    return [_row_to_episode(r) for r in conn.execute(sql, params).fetchall()]


def episodes_by_track_ids(
    conn: sqlite3.Connection, track_ids, limit: int = 50, search: str | None = None
) -> list[Episode]:
    """Fetch episodes by trackId, most recently played first, batching the IN list at 500."""
    ids = [int(t) for t in track_ids]
    if not ids:
        return []
    rows: list[sqlite3.Row] = []
    chunk_size = 500
    for start in range(0, len(ids), chunk_size):
        chunk = ids[start : start + chunk_size]
        placeholders = ",".join("?" * len(chunk))
        sql = _episode_select(conn) + f" WHERE e.ZSTORETRACKID IN ({placeholders})"
        params: list = list(chunk)
        if search:
            sql += " AND (e.ZTITLE LIKE ? OR p.ZTITLE LIKE ?)"
            like = f"%{search}%"
            params += [like, like]
        rows.extend(conn.execute(sql, params).fetchall())

    episodes = [_row_to_episode(r) for r in rows]
    # Sort after the batched queries: most recently played first, never played last
    episodes.sort(
        key=lambda e: (e.last_played is None, -(e.last_played.timestamp() if e.last_played else 0))
    )
    if limit and limit > 0:
        episodes = episodes[:limit]
    return episodes


def resolve_episode(conn: sqlite3.Connection, target: str, title: str | None = None) -> Episode:
    """Resolve a link, trackId or --title keyword to exactly one episode."""
    if title:
        matches = search_episodes(conn, title, limit=50)
        if not matches:
            raise PodxError(f'No episode in your library has "{title}" in its title. Try another '
                "keyword, or paste a link.")
        if len(matches) > 1:
            lines = [
                f'"{title}" matches {len(matches)} episodes. Pick one by trackId:'
            ]
            for ep in matches[:20]:
                date = ep.pub_date.strftime("%Y-%m-%d") if ep.pub_date else "----------"
                lines.append(f"  {ep.track_id}  {date}  {ep.show_title} — {ep.title}")
            raise PodxError("\n".join(lines))
        return matches[0]

    track_id = parse_track_id(target)
    if track_id is None:
        raise PodxError(
            "Could not read that input. Paste an Apple Podcasts episode link (the one "
            "with ?i=), give a bare trackId, or search with --title."
        )
    episode = get_episode(conn, track_id)
    if episode is None:
        raise PodxError("That episode is not in your Apple Podcasts library. Open it in the "
            "Podcasts app first.")
    return episode


@contextlib.contextmanager
def open_db(path: Path | None = None):
    """Open the database read-only and always close it."""
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()
