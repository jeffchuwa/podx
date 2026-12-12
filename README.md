# podx

[![tests](https://github.com/jeffchuwa/podx/actions/workflows/tests.yml/badge.svg)](https://github.com/jeffchuwa/podx/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![python: 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](pyproject.toml)
[![macOS 14+ · Apple silicon](https://img.shields.io/badge/macOS-14%2B%20%C2%B7%20Apple%20silicon-black.svg)](https://github.com/jeffchuwa/podx/releases/latest)

A Mac app that exports the transcripts the Apple **Podcasts** app has already generated
on your Mac into Markdown, plain text or SRT, then translates or summarizes them with
the AI provider of your choice: Claude, Gemini or OpenAI, through their APIs.

podx reads Apple's local database **read-only**. It never writes to it, never touches
the app's cache, and never downloads a transcript from the network.

---

## Install the app

1. Download **[Podx.dmg](https://github.com/jeffchuwa/podx/releases/latest/download/Podx.dmg)**
   from the [latest release](https://github.com/jeffchuwa/podx/releases/latest).
2. Open it and drag **Podx** into **Applications**.
3. Open Podx. It asks for **Full Disk Access** (see below), then add an API key under
   **Settings**.

Requirements: a Mac with **Apple silicon** (M1 or later) and **macOS 14** or later, with
the Apple **Podcasts** app used at least once. Nothing else: the app carries its own
Python. It is signed with a Developer ID and notarized by Apple, and it updates itself
(**Podx › Check for Updates…**).

For `translate` and `summarize` you need an API key for one of the three providers below.
**None is needed to install or run podx**: exporting works on its own, and podx tells you
what to connect if you ask for something that needs a provider.

### Grant Full Disk Access

The Podcasts library lives in a folder macOS protects. On first launch Podx explains
this and offers to open the right page: **System Settings › Privacy & Security › Full
Disk Access**. Switch on **Podx** (if it is not listed, click **+** and pick Podx in
Applications), then quit and reopen Podx. **Help › Check Apple Podcasts Access** tells
you whether it worked.

The permission belongs to each application separately: Terminal having it does not give
it to Podx, and the other way round.

### The command line

The app carries the `podx` command too. Choose **Podx › Install Command Line Tool…** to
put it at `~/.local/bin/podx` (add `~/.local/bin` to your PATH if needed). Run from
Terminal, it reads the Podcasts library with Terminal's permission, so give Terminal
Full Disk Access as well.

Without the app, podx also runs on any Mac with **Python 3.9 or newer**, using only the
standard library, so there is nothing to `pip install`:

```bash
pipx install git+https://github.com/jeffchuwa/podx.git
# or
uv tool install git+https://github.com/jeffchuwa/podx.git
# or run it straight from a clone
git clone https://github.com/jeffchuwa/podx.git && cd podx && ./podx --help
```

macOS cannot show a permission prompt while the screen is locked. If a job seems to
hang with no output, unlock the Mac and try again.

---

## Choose an AI provider

podx offers three providers, all called through their APIs with your own key. Pick
whichever you already pay for.

| Provider | What it uses | Billed |
| --- | --- | --- |
| `anthropic` *(default)* | **Claude API** | per token, by Anthropic |
| `gemini` | **Google Gemini API** | per token, by Google |
| `openai` | **OpenAI API** | per token, by OpenAI |

In the app, open **Settings**, paste a key into the provider you want and select it.
From the command line:

```bash
podx settings                                     # show the current setup
podx settings --provider gemini                   # switch provider
podx settings --provider openai --api-key -       # paste the key on stdin
podx settings --test                              # send one test request
```

`--api-key -` reads the key from standard input so it never lands in your shell
history. You can also pass it inline with `--api-key sk-...` if you prefer.

### If you have never chosen one

On a fresh install podx picks the first provider you already have a key for, including
one sitting in an environment variable, and otherwise the Claude API. `podx settings` marks this as
`[auto-detected]`. The moment you choose a provider yourself, that choice is honoured
from then on, even if it is temporarily unusable — nothing switches under your feet.

If nothing is usable yet, podx says so up front rather than failing halfway through:

- `podx settings` lists what is missing and the exact command to fix it.
- `podx summarize` and `podx translate` stop **before** exporting, so you never wait
  through a transcript export — or a three-minute wait for the Podcasts app — only to
  be told at the end that no provider was configured.
- The web interface shows a setup banner and switches off Summarize and Translate
  until a provider is connected, so exporting still works and nothing offers you an
  action that cannot run.

### Where to get a key

- Claude API — <https://console.anthropic.com/settings/keys>
- Gemini API — <https://aistudio.google.com/apikey>
- OpenAI API — <https://platform.openai.com/api-keys>

### Where keys are stored

In `~/.config/podx/config.json`, written with permission `0600` (readable only by your
user account):

```json
{
  "provider": "gemini",
  "api_keys": {
    "anthropic": "",
    "gemini": "AIza...",
    "openai": ""
  },
  "models": {},
  "output_root": ""
}
```

**podx ships with no keys of its own.** Every key is yours, stays on your Mac, and is
sent only to the provider you selected. Neither the CLI nor the web interface ever
displays or returns a full key — only a mask like `AIzaSyA…4Xk2`.

You can keep keys out of the file entirely by using environment variables instead. A
key stored in the config file wins; otherwise podx reads:

| Provider | Environment variable |
| --- | --- |
| `anthropic` | `ANTHROPIC_API_KEY` |
| `gemini` | `GEMINI_API_KEY`, then `GOOGLE_API_KEY` |
| `openai` | `OPENAI_API_KEY` |

To delete a stored key:

```bash
./podx settings --provider gemini --clear-api-key
```

### Models

Instead of naming a model per provider, podx takes three portable tiers and maps each
onto that provider's models:

| Tier | anthropic | gemini | openai |
| --- | --- | --- | --- |
| `fast` *(default)* | claude-haiku-5-5 | gemini-2.5-flash | gpt-5-mini |
| `balanced` | claude-sonnet-5-5 | gemini-2.5-flash | gpt-5 |
| `powerful` | claude-opus-5-5 | gemini-2.5-pro | gpt-5 |

Any other value is passed straight through, so you can always name a model directly:

```bash
podx summarize 1000787605034 --model gpt-4o
podx settings --provider openai --model gpt-4o    # or pin it as the default
```

---

## Why the transcript has to be opened in the app first

Apple generates transcripts server-side and only writes one to the local cache once
you actually open the **Transcript** panel for that episode. Until then there is
nothing on disk for podx to read.

When an episode has no cached transcript, podx opens it in the Podcasts app and waits
(up to `--wait` seconds, 180 by default) for the file to appear. All you have to do is:

1. Play the episode — you can pause again immediately.
2. Click the **Transcript** icon (the speech bubble) at the right of the play bar.

podx detects the file within a couple of seconds and carries on.

---

## The web interface

The Podx app is this interface in its own window. From the command line:

```bash
podx serve        # starts the local service and opens the page in your browser
```

Paste a link or pick from your cached episodes, choose what to do, watch progress live,
and open the results or reveal them in Finder. The service binds `127.0.0.1` only and is
guarded by a session token; see [Privacy and security](#privacy-and-security). Running
`podx serve` again while it is up reuses the running service and just opens the page.

The app runs its own copy of the service on a free port and stops it when you quit. If
you quit while a job is running, it asks first. Its log is at
`~/Library/Logs/Podx/podx.log` (**Help › Show Log**).

### Scripting

`podx run --json` prints newline-delimited JSON progress events instead of text, which
is the sane way to drive podx from another program:

```json
{"event": "episode", "track_id": 1000787441219, "title": "...", "show": "..."}
{"event": "log",     "message": "Exported 71 paragraphs, about 5163 words"}
{"event": "waiting", "seconds_left": 170}
{"event": "output",  "kind": "transcript", "path": "/...", "name": "transcript.md"}
{"event": "done"}
```

---

## Typical use

### Export a transcript

```bash
./podx export "https://podcasts.apple.com/us/podcast/some-show/id123?i=456"
./podx export 456 --format srt
./podx export 456 --no-timestamps --no-speakers
```

Anything that identifies the episode works: the full link, a bare `trackId`, or
`--title` with a keyword.

### Translate

```bash
./podx translate 456 --to zh
./podx translate ~/Documents/Podx/Show\ -\ Episode/transcript.md --to ja
```

The transcript is split on paragraph boundaries into chunks of about 2500 words. Each
chunk keeps its `**[HH:MM:SS] SPEAKER_x:**` prefix so the translation stays aligned
with the original. If a chunk fails partway through, the finished chunks are kept in a
`.partial` file.

### Summarize

```bash
./podx summarize 456                        # detailed, in English
./podx summarize 456 --style brief --lang zh
```

Transcripts under about 12000 words are summarized in one pass. Longer ones get
section notes first, which are then merged. Every `[HH:MM:SS]` in the result is checked
against the real paragraph start times and snapped onto the nearest one; anything more
than 90 seconds off is reported rather than silently corrected.

### Browse your library

```bash
./podx list --cached           # only episodes with a local transcript
./podx list --search "topic"
./podx info 456                # metadata and the TTML paths podx will look at
```

---

## Output

By default everything goes to:

```
~/Documents/Podx/<Show> - <Episode title>/
```

Change it with `--out DIR` for one run, or permanently:

```bash
./podx settings --output-root ~/Podcasts
export PODX_OUTPUT_ROOT=~/Podcasts       # or with an environment variable
```

Each episode folder holds:

| File | What it is |
| --- | --- |
| `transcript.md` / `.txt` / `.srt` | the exported transcript |
| `episode.json` | metadata, the source TTML path, and the export time — reused by translate and summarize |
| `translation.<lang>.md` | the translation |
| `summary.<lang>.md` | the summary |
| `*.partial` | work in progress, kept when an AI call fails midway |

Filenames have `/ : ? * " < > |` stripped and are truncated to 80 characters.

---

## Commands

| Command | What it does |
| --- | --- |
| `podx export` | export a transcript |
| `podx translate` | translate a transcript |
| `podx summarize` | summarize a transcript |
| `podx list` | list episodes in your library |
| `podx info` | show episode metadata and TTML paths |
| `podx settings` | choose a provider, manage keys and models |
| `podx run` | export, then optionally summarize and translate, in one go |
| `podx serve` | start the optional browser interface |

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | success |
| 1 | bad usage, or the episode could not be resolved |
| 2 | timed out waiting for a transcript to be cached |
| 3 | the AI provider failed |

---

## Privacy and security

- The Podcasts database is opened **read-only**. podx never writes to it.
- Transcripts leave your Mac only when you run `translate` or `summarize`, and only to
  the provider you chose. `export`, `list` and `info` are entirely offline.
- API keys live in `~/.config/podx/config.json` with mode `0600`, or in environment
  variables. They are never logged, never echoed by any API, and never bundled.
### The local web interface

Binding to `127.0.0.1` is **not** on its own an access boundary: every process on your
Mac can reach the port, and so can any web page you have open, through your browser.
Without protection, a page you visit could quietly shut podx down, queue jobs against
your API quota, or read your transcripts. `podx serve` therefore applies three checks,
and a request must pass all of them:

- **A session token.** Each run mints a random token. Every `/api/*` request has to
  carry it, in the `X-Podx-Token` header, the `t` query parameter, or the cookie the
  page received when it loaded. The token is written to `~/.config/podx/session.json`
  at mode 0600 and deleted when the service stops.
- **A `Host` check.** The `Host` header must name loopback and our own port. This is
  what defeats DNS rebinding, where an attacker's hostname resolves to `127.0.0.1` but
  still arrives carrying its own name.
- **An `Origin` check.** A request announcing any origin other than ours is refused, so
  a page on another site cannot make your browser act on its behalf.

The cookie is `HttpOnly` and `SameSite=Strict`, so page scripts cannot read it and it
is never attached to a cross-site request.

Beyond that, `/api/file` and `/api/reveal` are confined to the output folder and to
`.md` / `.txt` / `.srt` files; anything else returns 403.

If you open the page without a token — usually a stale bookmark after the browser
dropped the session cookie — you get a short page telling you to run `podx serve`
again, which reuses the running service and opens a URL that works.

---

## Development

```bash
python3 -m unittest discover tests -v
```

All tests use fixtures and temp directories. Nothing touches the real Podcasts
database, the real cache, your real config file, or the network.

To build the app (Apple silicon, Command Line Tools installed):

```bash
macapp/build.sh             # macapp/build/Podx.app, signed with your Developer ID if you have one
macapp/build.sh --install   # and copy it to /Applications
macapp/release.sh 2.1 "notes"   # notarize, publish to GitHub Releases, update the appcast
```

Layout:

```
podx                  entry point for running from a clone
macapp/               the Mac app: a native window around the web interface
  App.swift           the app (AppKit + WebKit, Sparkle for updates)
  build.sh            builds and signs macapp/build/Podx.app; --install copies it
  release.sh          notarizes and publishes a release to GitHub
  fetch-deps.sh       downloads the pinned Python and Sparkle it bundles
  makeicon.swift      draws the app icon
pyproject.toml        packaging; `podx` console script, no dependencies
src/podx/
  cli.py              argument parsing and terminal output
  actions.py          export / translate / summarize logic
  llm.py              the three AI providers, chunking, prompts
  config.py           ~/.config/podx/config.json
  paths.py            where output goes
  library.py          reading MTLibrary.sqlite
  ttml.py             TTML parsing
  render.py           markdown / txt / srt output
  server.py           the local web interface
  session.py          the session token guarding it
  events.py           the JSON event stream behind `--json`
  jobs.py             the job queue behind the web interface
  watch.py            waiting for a transcript to be cached
  web/index.html      the web interface itself
tests/                the test suite
```

---

## Known pitfalls

- **Full Disk Access is granted per application.** Terminal having it does not give
  Podx it, and the other way round.
- **macOS cannot ask for permission while the screen is locked.** Reads of the Podcasts
  library just fail; unlock and try again.
- **`open "https://podcasts.apple.com/..."` opens a browser**, not the app. podx uses
  `podcasts://` for that reason.

## Transcript rights

Transcripts are produced and owned by the podcasts you subscribe to. podx only reads
what the Podcasts app has already stored on your own Mac, for your own use. What you
then do with that text is your responsibility. This project is not affiliated with,
sponsored by, or endorsed by Apple.
