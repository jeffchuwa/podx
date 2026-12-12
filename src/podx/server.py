"""The local web interface: ThreadingHTTPServer, a serial job queue, and a JSON API.

Binds 127.0.0.1 only, and uses nothing outside the standard library.

Listening on loopback is not by itself an access boundary - any local process, and any
web page the user has open, can send requests to the port. Three checks close that gap,
and every request has to pass all of them:

* the Host header must name loopback and our own port, which defeats DNS rebinding
  (a hostile name resolving to 127.0.0.1 still arrives with its own Host);
* an Origin header, if present, must be our own origin, which blocks cross-site fetches;
* /api/* must carry this run's session token, in the X-Podx-Token header, the `t` query
  parameter, or the cookie the page picked up when it loaded.
"""

from __future__ import annotations

import html
import json
import queue
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import PodxError, __version__
from . import actions
from . import config
from . import jobs as jobs_mod
from . import library as lib
from . import llm, paths, session

DEFAULT_PORT = 47321
HOST = "127.0.0.1"

WEB_DIR = Path(__file__).resolve().parent / "web"
INDEX_HTML = WEB_DIR / "index.html"

ALLOWED_SUFFIXES = (".md", ".txt", ".srt")

TOKEN_HEADER = "X-Podx-Token"
TOKEN_PARAM = "t"
TOKEN_COOKIE = "podx_token"

#: Hostnames the browser may use to reach us. Anything else is someone else's name
#: pointed at our address.
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]", "::1")


def allowed_hosts(port: int) -> set:
    return {f"{host}:{port}" for host in LOOPBACK_HOSTS} | set(LOOPBACK_HOSTS)


def allowed_origins(port: int) -> set:
    return {
        f"{scheme}://{host}:{port}"
        for scheme in ("http",)
        for host in ("127.0.0.1", "localhost", "[::1]")
    }


# --------------------------------------------------------------------------
# Path restrictions
# --------------------------------------------------------------------------

def output_root() -> Path:
    return paths.output_root()


def safe_output_path(raw: str, *, require_file_suffix: bool = True) -> Path:
    """Confine a user-supplied path to the output folder; anything else raises."""
    if not raw:
        raise PermissionError("No path was given.")
    candidate = Path(raw).expanduser()
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise PermissionError("That path cannot be opened.") from exc
    root = output_root()
    if resolved != root and root not in resolved.parents:
        raise PermissionError("Only files inside the output folder can be opened.")
    if require_file_suffix and resolved.suffix.lower() not in ALLOWED_SUFFIXES:
        raise PermissionError("Only .md, .txt and .srt files can be viewed.")
    return resolved


# --------------------------------------------------------------------------
# A minimal Markdown to HTML converter
# --------------------------------------------------------------------------

_INLINE_BOLD = re.compile(r"\*\*(.+?)\*\*", re.S)
_INLINE_CODE = re.compile(r"`([^`]+)`")


def _inline(text: str) -> str:
    out = html.escape(text)
    out = _INLINE_CODE.sub(lambda m: f"<code>{m.group(1)}</code>", out)
    out = _INLINE_BOLD.sub(lambda m: f"<strong>{m.group(1)}</strong>", out)
    return out


def markdown_to_html(text: str) -> str:
    """Just enough conversion: # headings, **bold**, - lists, paragraphs."""
    lines = text.splitlines()
    parts: list[str] = []
    para: list[str] = []
    in_list = False

    def flush_para() -> None:
        nonlocal para
        if para:
            parts.append(f"<p>{_inline(' '.join(para))}</p>")
            para = []

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            parts.append("</ul>")
            in_list = False

    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            flush_para()
            close_list()
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            flush_para()
            close_list()
            level = len(heading.group(1))
            parts.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            continue
        item = re.match(r"^[-*]\s+(.*)$", line)
        if item:
            flush_para()
            if not in_list:
                parts.append("<ul>")
                in_list = True
            parts.append(f"<li>{_inline(item.group(1))}</li>")
            continue
        close_list()
        para.append(line.strip())
    flush_para()
    close_list()
    return "\n".join(parts)


FILE_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
:root {{ color-scheme: light dark; }}
body {{ max-width: 820px; margin: 0 auto; padding: 32px 20px 80px;
  font: 16px/1.75 -apple-system, BlinkMacSystemFont, "Helvetica Neue", sans-serif; }}
h1 {{ font-size: 1.5rem; line-height: 1.35; }}
h2 {{ font-size: 1.2rem; margin-top: 2em; }}
code, pre {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: .9em; }}
pre {{ white-space: pre-wrap; word-break: break-word; }}
ul {{ padding-left: 1.3em; }}
li {{ margin: .35em 0; }}
.meta {{ opacity: .6; font-size: .85rem; margin-bottom: 2em; }}
</style></head><body>
<div class="meta">{path}</div>
{body}
</body></html>"""


#: Shown when someone opens the page without this run's token - most often a stale
#: bookmark after the browser dropped the session cookie.
RELAUNCH_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>podx</title>
<style>
:root { color-scheme: light dark; }
body { max-width: 620px; margin: 0 auto; padding: 60px 22px;
  font: 16px/1.7 -apple-system, BlinkMacSystemFont, "Helvetica Neue", sans-serif; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  background: rgba(127,127,127,.16); padding: 2px 6px; border-radius: 5px; }
</style></head><body>
<h1>podx is running</h1>
<p>This page needs the session token for the current run, and this tab does not have it.
That is what stops other programs and other websites from driving podx behind your back.</p>
<p>To open a working page, run <code>podx serve</code> again, or double-click
<code>Podx.app</code>. It will reuse the service already running and open the right URL.</p>
</body></html>"""


def render_file_page(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() == ".md":
        body = markdown_to_html(text)
    else:
        body = f"<pre>{html.escape(text)}</pre>"
    return FILE_PAGE.format(
        title=html.escape(path.name), path=html.escape(str(path)), body=body
    )


# --------------------------------------------------------------------------
# Handler
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = f"podx/{__version__}"
    protocol_version = "HTTP/1.1"

    # Injected by build_server
    queue_ref: jobs_mod.JobQueue = None  # type: ignore[assignment]
    token_ref: str = ""

    def log_message(self, fmt, *args):  # noqa: A003 - stay quiet
        return

    # -- Response helpers --------------------------------------------------

    def _send(self, code: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # The token is a credential: keep it out of Referer headers on any link out.
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, data, code: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _error(self, message: str, code: int = 400) -> None:
        self._json({"error": message}, code)

    def _html(self, text: str, code: int = 200, extra: dict | None = None) -> None:
        self._send(code, text.encode("utf-8"), "text/html; charset=utf-8", extra)

    def _body_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("The request body is not valid JSON.") from exc
        if not isinstance(data, dict):
            raise ValueError("The request body must be a JSON object.")
        return data

    # -- Authorization -----------------------------------------------------

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    def _host_ok(self) -> bool:
        """The Host header must name loopback and our port. This stops DNS rebinding."""
        host = (self.headers.get("Host") or "").strip().lower()
        return host in allowed_hosts(self.port)

    def _origin_ok(self) -> bool:
        """A cross-site page announces itself in Origin; only our own is allowed."""
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True  # same-origin GETs and non-browser clients send none
        return origin.lower() in allowed_origins(self.port)

    def _cookie_token(self) -> str:
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == TOKEN_COOKIE:
                return value.strip()
        return ""

    def _presented_token(self, params: dict | None = None) -> str:
        """The token from the header, the query string, or the cookie, in that order."""
        header = (self.headers.get(TOKEN_HEADER) or "").strip()
        if header:
            return header
        if params:
            values = params.get(TOKEN_PARAM) or []
            if values and values[0].strip():
                return values[0].strip()
        return self._cookie_token()

    def _token_ok(self, params: dict | None = None) -> bool:
        if not self.token_ref:
            return True  # no token configured: nothing to check
        return secrets.compare_digest(self._presented_token(params), self.token_ref)

    def _guard(self, params: dict | None = None) -> bool:
        """Run the shared checks. Returns False once a refusal has been sent."""
        if not self._host_ok():
            self._error(
                "This service only answers requests addressed to 127.0.0.1.", 403
            )
            return False
        if not self._origin_ok():
            self._error("Cross-origin requests are not accepted.", 403)
            return False
        return True

    # -- Routing -----------------------------------------------------------

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        params = urllib.parse.parse_qs(parsed.query)
        try:
            if not self._guard(params):
                return None
            if path == "/":
                return self._serve_index(params)
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if not self._token_ok(params):
                return self._unauthorized()
            if path == "/api/jobs":
                return self._json(
                    [j.summary_dict() for j in self.queue_ref.recent(jobs_mod.MAX_JOBS_KEPT)]
                )
            m = re.fullmatch(r"/api/jobs/([0-9a-zA-Z]+)", path)
            if m:
                job = self.queue_ref.get(m.group(1))
                if job is None:
                    return self._error("No such job. The service may have restarted.", 404)
                return self._json(job.to_dict())
            m = re.fullmatch(r"/api/jobs/([0-9a-zA-Z]+)/events", path)
            if m:
                return self._serve_events(m.group(1))
            if path == "/api/file":
                return self._serve_file(params.get("path", [""])[0])
            if path == "/api/library":
                return self._serve_library(params)
            if path == "/api/settings":
                return self._get_settings()
            return self._error("No such endpoint.", 404)
        except PermissionError as exc:
            return self._error(str(exc), 403)
        except PodxError as exc:
            return self._error(exc.message, 400)
        except Exception as exc:  # noqa: BLE001
            return self._error(f"Server error: {exc}", 500)

    def do_POST(self):  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        params = urllib.parse.parse_qs(parsed.query)
        try:
            if not self._guard(params):
                return None
            if not self._token_ok(params):
                return self._unauthorized()
            if path == "/api/jobs":
                return self._create_job()
            if path == "/api/reveal":
                return self._reveal()
            if path == "/api/settings":
                return self._save_settings()
            if path == "/api/settings/test":
                return self._test_settings()
            if path == "/api/quit":
                return self._quit()
            return self._error("No such endpoint.", 404)
        except PermissionError as exc:
            return self._error(str(exc), 403)
        except PodxError as exc:
            return self._error(exc.message, 400)
        except ValueError as exc:
            return self._error(str(exc), 400)
        except Exception as exc:  # noqa: BLE001
            return self._error(f"Server error: {exc}", 500)

    # -- Endpoints ---------------------------------------------------------

    def _unauthorized(self) -> None:
        self._error(
            "This request did not carry a valid podx session token. Reopen the page "
            "with `podx serve`.",
            401,
        )

    def _serve_index(self, params: dict) -> None:
        """Serve the page, and hand the browser a cookie so a reload keeps working."""
        if not self._token_ok(params):
            return self._html(RELAUNCH_PAGE, 401)
        try:
            text = INDEX_HTML.read_text(encoding="utf-8")
        except OSError:
            return self._error("index.html is missing; the install looks incomplete.", 500)
        extra = {}
        if self.token_ref:
            # SameSite=Strict keeps the cookie off any cross-site request, so a page on
            # another origin cannot ride it. Session-scoped: no Expires, no Max-Age.
            extra["Set-Cookie"] = (
                f"{TOKEN_COOKIE}={self.token_ref}; Path=/; SameSite=Strict; HttpOnly"
            )
        self._html(text, extra=extra)

    def _create_job(self) -> None:
        data = self._body_json()
        raw_input = str(data.get("input") or "").strip()
        if not raw_input:
            raise ValueError("Paste an Apple Podcasts link, or enter a trackId.")
        if lib.parse_track_id(raw_input) is None:
            raise ValueError(
                "Could not read that input. Paste an episode link (the one with ?i=), "
                "or enter a trackId."
            )

        requested = data.get("actions") or ["export"]
        if not isinstance(requested, list):
            raise ValueError("actions must be an array.")
        chosen = [a for a in requested if a in jobs_mod.VALID_ACTIONS]
        if "export" not in chosen:
            chosen.insert(0, "export")
        if not chosen:
            raise ValueError("Pick at least one thing to do.")

        if [a for a in chosen if a in ("summarize", "translate")]:
            # Refuse now rather than after the export: the page hides these actions
            # when no provider is ready, but the API must not rely on that.
            llm.ensure_ready()

        try:
            wait = int(data.get("wait", 300))
        except (TypeError, ValueError):
            raise ValueError("The wait time must be a number of seconds.") from None

        job = self.queue_ref.submit(
            input=raw_input,
            actions=chosen,
            summary_lang=str(data.get("summary_lang") or config.summary_lang()),
            summary_style=("brief" if data.get("summary_style") == "brief" else "detailed"),
            summary_model=str(data.get("summary_model") or llm.DEFAULT_SUMMARIZE_MODEL),
            translate_to=str(data.get("translate_to") or "en"),
            translate_model=str(data.get("translate_model") or llm.DEFAULT_TRANSLATE_MODEL),
            wait=max(0, wait),
        )
        self._json({"id": job.id}, 201)

    def _serve_events(self, job_id: str) -> None:
        job = self.queue_ref.get(job_id)
        if job is None:
            return self._error("No such job. The service may have restarted.", 404)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        sub = job.subscribe()
        try:
            while True:
                try:
                    kind, payload = sub.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if kind == "status":
                    chunk = f"event: status\ndata: {payload}\n\n"
                else:
                    chunk = "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
                self.wfile.write(chunk.encode("utf-8"))
                self.wfile.flush()
                if kind == "status" and payload in (
                    jobs_mod.STATUS_DONE,
                    jobs_mod.STATUS_ERROR,
                ):
                    return
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        finally:
            job.unsubscribe(sub)

    def _serve_file(self, raw: str) -> None:
        path = safe_output_path(raw)
        if not path.is_file():
            return self._error("That file no longer exists.", 404)
        self._html(render_file_page(path))

    def _reveal(self) -> None:
        data = self._body_json()
        path = safe_output_path(str(data.get("path") or ""), require_file_suffix=False)
        if not path.exists():
            return self._error("That path no longer exists.", 404)
        cmd = ["open", "-R", str(path)] if path.is_file() else ["open", str(path)]
        try:
            subprocess.run(cmd, capture_output=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return self._error("Could not open Finder. Open the output folder by hand.", 500)
        self._json({"ok": True})

    def _serve_library(self, params: dict) -> None:
        def first(name: str, default: str = "") -> str:
            values = params.get(name) or [default]
            return values[0]

        cached_only = first("cached", "") in ("1", "true", "yes")
        try:
            limit = max(1, min(200, int(first("limit", "30") or 30)))
        except ValueError:
            limit = 30
        search = first("q", "").strip() or None

        # Scan the cache once. find_ttml() per episode redoes a six-level glob for
        # every uncached episode, which measured at 48 seconds on a real library.
        cached = lib.cached_track_ids()
        with lib.open_db() as conn:
            if cached_only:
                episodes = lib.episodes_by_track_ids(conn, cached, limit=limit, search=search)
            else:
                episodes = lib.list_episodes(conn, limit=limit, search=search)

        rows = [
            {
                "track_id": ep.track_id,
                "date": ep.pub_date.strftime("%Y-%m-%d") if ep.pub_date else "",
                "show": ep.show_title,
                "title": ep.title,
                "cached": ep.track_id in cached,
            }
            for ep in episodes
        ]
        self._json(rows)

    # -- Settings ----------------------------------------------------------

    def _settings_payload(self) -> dict:
        """Describe every provider. API keys are never sent back, only a mask."""
        providers = []
        for name in config.PROVIDERS:
            key = config.api_key(name)
            providers.append(
                {
                    "id": name,
                    "label": config.PROVIDER_LABELS[name],
                    "needs_key": True,
                    "model": config.model_override(name),
                    "default_models": llm.PROVIDER_TIER_MODELS.get(name, {}),
                    "has_key": bool(key),
                    "key_masked": config.mask(key),
                    "key_source": config.api_key_source(name),
                    "key_url": config.KEY_CONSOLE_URLS.get(name, ""),
                    "env_vars": list(config.ENV_KEYS.get(name, ())),
                    "ready": bool(key),
                }
            )
        ready = [p["id"] for p in providers if p["ready"]]
        return {
            "provider": llm.active_provider(),
            "chosen": bool(config.stored_provider()),
            "providers": providers,
            # The page needs this to avoid offering actions that cannot possibly run.
            "ready": bool(ready),
            "ready_providers": ready,
            "config_path": str(config.config_path()),
            "output_root": str(paths.default_output_root()),
            "summary_lang": config.summary_lang(),
        }

    def _get_settings(self) -> None:
        self._json(self._settings_payload())

    def _save_settings(self) -> None:
        data = self._body_json()

        provider = data.get("provider")
        if provider is not None:
            if provider not in config.PROVIDERS:
                raise ValueError(f"Provider must be one of: {', '.join(config.PROVIDERS)}.")
            config.set_provider(provider)

        # keys: {provider: value}. An empty value means "leave it alone", because the
        # UI never echoes a stored key back into the field.
        keys = data.get("keys")
        if isinstance(keys, dict):
            for name, value in keys.items():
                if name in config.KEYED_PROVIDERS and isinstance(value, str) and value.strip():
                    config.set_api_key(value.strip(), name)

        for name in data.get("clear") or []:
            if name in config.KEYED_PROVIDERS:
                config.clear_api_key(name)

        models = data.get("models")
        if isinstance(models, dict):
            for name, value in models.items():
                if name in config.PROVIDERS and isinstance(value, str):
                    config.set_model(value.strip(), name)

        root = data.get("output_root")
        if isinstance(root, str):
            config.set_output_root(root.strip())

        lang = data.get("summary_lang")
        if isinstance(lang, str) and lang.strip():
            config.set_summary_lang(lang)

        self._json(self._settings_payload())

    def _test_settings(self) -> None:
        provider = llm.active_provider()
        try:
            reply = llm.test_connection()
        except PodxError as exc:
            return self._json({"ok": False, "provider": provider, "error": exc.message}, 200)
        self._json({"ok": True, "provider": provider, "reply": reply.strip()[:200]})

    def _quit(self) -> None:
        self._json({"ok": True})
        server = self.server
        threading.Timer(0.5, server.shutdown).start()


# --------------------------------------------------------------------------
# Startup
# --------------------------------------------------------------------------

def port_in_use(port: int, host: str = HOST) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def build_server(
    port: int = DEFAULT_PORT,
    host: str = HOST,
    runner=jobs_mod.execute,
    token: str | None = None,
) -> tuple[ThreadingHTTPServer, jobs_mod.JobQueue]:
    """Build the server. Its token is minted here and left on `httpd.podx_token`."""
    token = session.new_token() if token is None else token
    job_queue = jobs_mod.JobQueue(runner=runner)
    handler = type(
        "BoundHandler", (Handler,), {"queue_ref": job_queue, "token_ref": token}
    )
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    httpd.podx_token = token  # type: ignore[attr-defined]
    return httpd, job_queue


def open_browser(url: str) -> None:
    try:
        subprocess.run(["open", url], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def page_url(port: int, token: str) -> str:
    base = f"http://{HOST}:{port}/"
    return f"{base}?{TOKEN_PARAM}={urllib.parse.quote(token)}" if token else base


def _watch_parent(httpd: ThreadingHTTPServer) -> None:
    """In app mode the native app holds our stdin open. EOF means it is gone."""
    def run() -> None:
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except (OSError, ValueError):
            pass
        httpd.shutdown()

    threading.Thread(target=run, name="podx-parent-watch", daemon=True).start()


def serve(
    port: int = DEFAULT_PORT, open_page: bool = True, log=print, app: bool = False
) -> int:
    """Run the web interface until Quit, Ctrl-C or, in app mode, the app going away.

    ``app`` is how Podx.app drives this: no browser, one JSON line on stdout once the
    server is listening (the app reads the URL from it), and shut down when stdin
    closes or SIGTERM arrives, so the server never outlives the app.
    """
    if app:
        open_page = False
    if port and port_in_use(port):
        # Already running - most likely a second double-click of Podx.app. Reuse it,
        # taking the token from the session file so the page it opens actually works.
        existing = session.token_for_port(port)
        if existing is None:
            log(
                f"Something is already listening on port {port}, but it is not a podx "
                "instance this account started. Use --port to pick another port."
            )
            return 1
        url = page_url(port, existing)
        log(f"podx is already running. Opening {url}")
        if open_page:
            open_browser(url)
        return 0

    httpd, job_queue = build_server(port)
    token = httpd.podx_token  # type: ignore[attr-defined]
    actual_port = httpd.server_address[1]
    url = page_url(actual_port, token)
    session.write(actual_port, token)

    log(f"podx is running at {url}")
    if app:
        signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=httpd.shutdown).start())
        _watch_parent(httpd)
        sys.stdout.write(json.dumps({"url": url, "port": actual_port}) + "\n")
        sys.stdout.flush()
    else:
        log("That URL carries this run's session token; requests without it are refused.")
        log("Click Quit in the page, or press Ctrl-C here, to stop it.")
    if open_page:
        threading.Timer(0.3, open_browser, args=(url,)).start()
    try:
        httpd.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        log("Stopped.")
    finally:
        httpd.server_close()
        job_queue.stop()
        session.clear(actual_port)
    return 0
