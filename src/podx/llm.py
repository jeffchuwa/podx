"""Translation and summarisation through one of four AI providers ("portals").

* ``claude-cli``  - the Claude Code CLI you are already signed in to, so the work is
  billed against your existing Claude subscription rather than per token. Runs
  ``claude -p --no-session-persistence --model <model> --output-format text`` with the
  prompt on stdin. Do not add ``--bare``: it skips the keychain, where the sign-in
  credentials live, and every call comes back ``Not logged in - Please run /login``.
* ``anthropic``   - Claude API.
* ``gemini``      - Google Gemini API.
* ``openai``      - OpenAI API.

The three API providers are called over plain HTTPS with ``urllib`` from the standard
library, so podx never needs a third-party SDK installed. Which provider is used comes
from ``~/.config/podx/config.json``; keys are supplied by the user and are only read
from that file or from the environment.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import EXIT_LLM, PodxError
from . import config

TRANSLATE_CHUNK_WORDS = 2500
SUMMARY_SINGLE_PASS_WORDS = 12000
SUMMARY_CHUNK_WORDS = 6000

RETRIES = 2  # two further attempts after the first failure
CALL_TIMEOUT = 1800  # a single call may take at most 30 minutes

# Paragraph prefixes: **[HH:MM:SS] SPEAKER_x:** / **[HH:MM:SS]** / **SPEAKER_x:**
PREFIX_RE = re.compile(r"^\*\*(?:\[\d{2}:\d{2}:\d{2}\])?\s*(?:[^*]*?:)?\*\*\s*")


# --------------------------------------------------------------------------
# Models
#
# Every provider names its models differently, so podx accepts three portable
# tiers - fast / balanced / powerful - and maps them per provider. Anything else
# is passed through untouched, so you can always name a specific model id.
# --------------------------------------------------------------------------

TIER_FAST = "fast"
TIER_BALANCED = "balanced"
TIER_POWERFUL = "powerful"
TIERS = (TIER_FAST, TIER_BALANCED, TIER_POWERFUL)

DEFAULT_TRANSLATE_MODEL = TIER_BALANCED
DEFAULT_SUMMARIZE_MODEL = TIER_BALANCED

#: Vendor names that people type out of habit, folded onto a tier.
TIER_ALIASES = {
    "haiku": TIER_FAST,
    "sonnet": TIER_BALANCED,
    "opus": TIER_POWERFUL,
    "flash": TIER_FAST,
    "pro": TIER_POWERFUL,
    "mini": TIER_FAST,
}

#: Model ids used for each tier. Override any of these per provider with
#: `podx settings --provider <name> --model <model-id>`.
PROVIDER_TIER_MODELS = {
    config.PROVIDER_CLAUDE_CLI: {
        # The CLI takes its own short aliases and resolves them itself.
        TIER_FAST: "haiku",
        TIER_BALANCED: "sonnet",
        TIER_POWERFUL: "opus",
    },
    config.PROVIDER_ANTHROPIC: {
        TIER_FAST: "claude-haiku-4-5",
        TIER_BALANCED: "claude-sonnet-5",
        TIER_POWERFUL: "claude-opus-5",
    },
    config.PROVIDER_GEMINI: {
        TIER_FAST: "gemini-2.5-flash",
        TIER_BALANCED: "gemini-2.5-flash",
        TIER_POWERFUL: "gemini-2.5-pro",
    },
    config.PROVIDER_OPENAI: {
        TIER_FAST: "gpt-5-mini",
        TIER_BALANCED: "gpt-5",
        TIER_POWERFUL: "gpt-5",
    },
}


def resolve_model(model: str, provider: str | None = None) -> str:
    """Turn a tier (or a vendor alias) into a concrete model id for this provider.

    A model id we do not recognise is returned unchanged, so any current or future
    model can be named directly.
    """
    provider = provider or active_provider()
    raw = (model or "").strip()
    tier = raw.lower()
    tier = TIER_ALIASES.get(tier, tier)
    if tier in TIERS:
        override = config.model_override(provider)
        if override:
            return override
        return PROVIDER_TIER_MODELS.get(provider, {}).get(tier, raw)
    return raw


# --------------------------------------------------------------------------
# Provider 1: the Claude Code CLI
# --------------------------------------------------------------------------

# A process launched from a .app gets PATH=/usr/bin:/bin:/usr/sbin:/sbin, so
# which() will not find claude. Probe the usual install locations in order.
CLI_SEARCH_PATHS = (
    "~/.local/bin/claude",
    "/opt/homebrew/bin/claude",
    "/usr/local/bin/claude",
    "~/.claude/local/claude",
    "~/.bun/bin/claude",
    "~/.npm-global/bin/claude",
)

# PATH prefix handed to the subprocess (claude may shell out to helpers of its own).
PATH_PREFIX = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")

_cached_binary: str | None = None


def _is_executable(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def find_claude_binary() -> str | None:
    """Look for claude on PATH, then in the usual places. None is never cached."""
    found = shutil.which("claude")
    if found and _is_executable(Path(found)):
        return found
    for raw in CLI_SEARCH_PATHS:
        candidate = Path(raw).expanduser()
        if _is_executable(candidate):
            return str(candidate)
    return None


def claude_binary() -> str:
    global _cached_binary
    if _cached_binary and _is_executable(Path(_cached_binary)):
        return _cached_binary
    found = find_claude_binary()
    if not found:
        alternatives = [n for n in config.KEYED_PROVIDERS if provider_ready(n)]
        if alternatives:
            fix = (
                "You already have a key for "
                + ", ".join(alternatives)
                + f". Switch with:  podx settings --provider {alternatives[0]}"
            )
        else:
            fix = (
                "Either install the Claude Code CLI (https://claude.com/claude-code) "
                "and sign in, or use an API provider:\n"
                "  podx settings --provider openai    --api-key -\n"
                "  podx settings --provider anthropic --api-key -\n"
                "  podx settings --provider gemini    --api-key -"
            )
        raise PodxError(
            "The claude command is not installed on this Mac, so the Claude Code CLI "
            f"provider cannot be used.\n{fix}",
            EXIT_LLM,
            retryable=False,
        )
    _cached_binary = found
    return found


def reset_binary_cache() -> None:
    global _cached_binary
    _cached_binary = None


def subprocess_env(base: dict | None = None) -> dict:
    """Environment for the claude subprocess: full PATH, and a HOME and USER."""
    env = dict(os.environ if base is None else base)
    prefix = [str(Path(p).expanduser()) for p in PATH_PREFIX]
    existing = [p for p in (env.get("PATH") or "").split(os.pathsep) if p]
    merged = prefix + [p for p in existing if p not in prefix]
    env["PATH"] = os.pathsep.join(merged)
    if not env.get("HOME"):
        env["HOME"] = str(Path.home())
    if not env.get("USER"):
        try:
            env["USER"] = getpass.getuser()
        except Exception:  # noqa: BLE001 - not worth failing over
            pass
    return env


def build_command(model: str) -> list[str]:
    return [
        claude_binary(),
        "-p",
        "--no-session-persistence",
        "--model",
        model,
        "--output-format",
        "text",
    ]


def call_claude_cli(prompt: str, model: str, timeout: int = CALL_TIMEOUT) -> str:
    """One call. A non-zero exit or empty output both count as a failure."""
    model_id = resolve_model(model, config.PROVIDER_CLAUDE_CLI)
    try:
        proc = subprocess.run(
            build_command(model_id),
            input=prompt,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=subprocess_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise PodxError(
            f"The claude command did not return within {timeout} seconds.", EXIT_LLM
        ) from exc
    except OSError as exc:
        raise PodxError(
            f"Could not start claude ({exc}). Check that the Claude Code CLI works.",
            EXIT_LLM,
            retryable=False,
        ) from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = detail[-1] if detail else f"exit code {proc.returncode}"
        signed_out = "not logged in" in " ".join(detail).lower()
        raise PodxError(
            f"The claude command failed ({tail}). "
            + (
                "Run `claude` once and sign in, then try again."
                if signed_out
                else "Check that Claude Code is signed in, then try again."
            ),
            EXIT_LLM,
            retryable=not signed_out,
        )

    out = (proc.stdout or "").strip()
    if not out:
        raise PodxError("The claude command returned nothing. Try again.", EXIT_LLM)
    return out


# --------------------------------------------------------------------------
# Providers 2-4: HTTP APIs
#
# Called with urllib so that podx stays dependency-free. Each provider gets a
# small request builder and response reader; everything else is shared.
# --------------------------------------------------------------------------

API_MAX_TOKENS = 16000
USER_AGENT = "podx"

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def _missing_key_error(provider: str) -> PodxError:
    label = config.PROVIDER_LABELS.get(provider, provider)
    url = config.KEY_CONSOLE_URLS.get(provider, "")
    where = f" You can create one at {url}." if url else ""
    return PodxError(
        f"No API key set for {label}. Add one in Settings, or run "
        f"`podx settings --provider {provider} --api-key <key>`.{where}",
        EXIT_LLM,
        retryable=False,
    )


def _http_post_json(url: str, headers: dict, payload: dict, timeout: int) -> dict:
    """POST JSON and return the decoded response, mapping failures to PodxError."""
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    request.add_header("User-Agent", USER_AGENT)
    for name, value in headers.items():
        request.add_header(name, value)

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise _http_status_error(exc) from exc
    except urllib.error.URLError as exc:
        raise PodxError(
            f"Could not reach the API ({exc.reason}). Check your network and try again.",
            EXIT_LLM,
        ) from exc
    except TimeoutError as exc:
        raise PodxError(
            f"The API did not respond within {timeout} seconds.", EXIT_LLM
        ) from exc
    except OSError as exc:
        raise PodxError(f"Could not reach the API ({exc}).", EXIT_LLM) from exc

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PodxError("The API returned a response podx could not read.", EXIT_LLM) from exc
    if not isinstance(data, dict):
        raise PodxError("The API returned a response podx could not read.", EXIT_LLM)
    return data


def _http_status_error(exc: urllib.error.HTTPError) -> PodxError:
    """Turn an HTTP error into a message worth showing, and say if a retry may help."""
    status = exc.code
    try:
        detail = json.loads(exc.read().decode("utf-8"))
        message = detail.get("error", {})
        message = message.get("message") if isinstance(message, dict) else str(message)
    except Exception:  # noqa: BLE001 - error bodies are not guaranteed to be JSON
        message = ""
    message = (message or exc.reason or "").strip()

    if status in (401, 403):
        return PodxError(
            f"The API rejected your key ({status}: {message}). "
            "Check the key in Settings.",
            EXIT_LLM,
            retryable=False,
        )
    if status == 404:
        return PodxError(
            f"The API does not know that model ({status}: {message}). "
            "Pick a different model in Settings.",
            EXIT_LLM,
            retryable=False,
        )
    if status == 429:
        return PodxError(
            f"Rate limited by the API ({message}). podx will retry shortly.", EXIT_LLM
        )
    if status >= 500:
        return PodxError(
            f"The API had a server-side error ({status}: {message}). podx will retry.",
            EXIT_LLM,
        )
    return PodxError(
        f"The API refused the request ({status}: {message}).", EXIT_LLM, retryable=False
    )


def _truncation_warning(log, model: str) -> None:
    if log is not None:
        log(f"  Warning: {model} hit its output limit, so this chunk may be cut short.")


def call_anthropic_api(prompt: str, model: str, timeout: int, log=None) -> str:
    key = config.api_key(config.PROVIDER_ANTHROPIC)
    if not key:
        raise _missing_key_error(config.PROVIDER_ANTHROPIC)
    model_id = resolve_model(model, config.PROVIDER_ANTHROPIC)
    data = _http_post_json(
        ANTHROPIC_URL,
        {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION},
        {
            "model": model_id,
            "max_tokens": API_MAX_TOKENS,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout,
    )

    stop_reason = data.get("stop_reason")
    if stop_reason == "refusal":
        raise PodxError(
            "The model declined to answer this request.", EXIT_LLM, retryable=False
        )
    parts = [
        block.get("text") or ""
        for block in data.get("content") or []
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    text = "".join(parts).strip()
    if stop_reason == "max_tokens":
        _truncation_warning(log, model_id)
    if not text:
        raise PodxError("The Claude API returned nothing. Try again.", EXIT_LLM)
    return text


def call_openai_api(prompt: str, model: str, timeout: int, log=None) -> str:
    key = config.api_key(config.PROVIDER_OPENAI)
    if not key:
        raise _missing_key_error(config.PROVIDER_OPENAI)
    model_id = resolve_model(model, config.PROVIDER_OPENAI)
    # Deliberately minimal: newer reasoning models reject max_tokens and temperature,
    # and every chat model accepts this shape.
    data = _http_post_json(
        OPENAI_URL,
        {"Authorization": f"Bearer {key}"},
        {"model": model_id, "messages": [{"role": "user", "content": prompt}]},
        timeout,
    )

    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise PodxError("The OpenAI API returned nothing. Try again.", EXIT_LLM)
    first = choices[0]
    if first.get("finish_reason") == "content_filter":
        raise PodxError(
            "OpenAI's content filter blocked this request.", EXIT_LLM, retryable=False
        )
    text = ((first.get("message") or {}).get("content") or "").strip()
    if first.get("finish_reason") == "length":
        _truncation_warning(log, model_id)
    if not text:
        raise PodxError("The OpenAI API returned nothing. Try again.", EXIT_LLM)
    return text


def call_gemini_api(prompt: str, model: str, timeout: int, log=None) -> str:
    key = config.api_key(config.PROVIDER_GEMINI)
    if not key:
        raise _missing_key_error(config.PROVIDER_GEMINI)
    model_id = resolve_model(model, config.PROVIDER_GEMINI)
    # No maxOutputTokens: on the 2.5 "thinking" models that budget also covers
    # reasoning tokens, and capping it can return a candidate with no text at all.
    data = _http_post_json(
        GEMINI_URL.format(model=urllib.parse.quote(model_id, safe="")),
        {"x-goog-api-key": key},
        {"contents": [{"role": "user", "parts": [{"text": prompt}]}]},
        timeout,
    )

    blocked = (data.get("promptFeedback") or {}).get("blockReason")
    if blocked:
        raise PodxError(
            f"Gemini blocked this request ({blocked}).", EXIT_LLM, retryable=False
        )
    candidates = data.get("candidates") or []
    if not candidates or not isinstance(candidates[0], dict):
        raise PodxError("The Gemini API returned nothing. Try again.", EXIT_LLM)
    first = candidates[0]
    reason = first.get("finishReason")
    if reason in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST"):
        raise PodxError(
            f"Gemini stopped for safety reasons ({reason}).", EXIT_LLM, retryable=False
        )
    parts = (first.get("content") or {}).get("parts") or []
    text = "".join(
        part.get("text") or "" for part in parts if isinstance(part, dict)
    ).strip()
    if reason == "MAX_TOKENS":
        _truncation_warning(log, model_id)
    if not text:
        raise PodxError("The Gemini API returned nothing. Try again.", EXIT_LLM)
    return text


# --------------------------------------------------------------------------
# Dispatch
# --------------------------------------------------------------------------

API_CALLERS = {
    config.PROVIDER_ANTHROPIC: call_anthropic_api,
    config.PROVIDER_GEMINI: call_gemini_api,
    config.PROVIDER_OPENAI: call_openai_api,
}


def provider_ready(name: str) -> bool:
    """Can this provider actually be used right now?"""
    if name == config.PROVIDER_CLAUDE_CLI:
        return find_claude_binary() is not None
    return bool(config.api_key(name))


def ready_providers() -> list:
    return [name for name in config.PROVIDERS if provider_ready(name)]


def active_provider() -> str:
    """The provider to use: the user's choice, or the best guess on a fresh install.

    Claude Code is only the default when it is actually installed. Someone who has
    never opened Settings but does have, say, OPENAI_API_KEY in their environment gets
    that instead of a dead end. Once a choice is saved it is always honoured, even if
    that provider is currently unusable, so nothing switches under the user's feet.
    """
    chosen = config.stored_provider()
    if chosen:
        return chosen
    ready = ready_providers()
    return ready[0] if ready else config.DEFAULT_PROVIDER


def ensure_ready() -> None:
    """Fail before any long work if the active provider cannot run.

    Without this the user waits through an export - and possibly a three-minute wait
    for the Podcasts app to cache the transcript - only to be told at the very end
    that no AI provider was ever configured.
    """
    name = active_provider()
    if provider_ready(name):
        return
    if name == config.PROVIDER_CLAUDE_CLI:
        claude_binary()  # raises with the full install-or-switch guidance
    raise _missing_key_error(name)


def call_model(prompt: str, model: str, timeout: int = CALL_TIMEOUT, log=None) -> str:
    """Send one prompt to whichever provider is configured."""
    provider = active_provider()
    caller = API_CALLERS.get(provider)
    if caller is not None:
        return caller(prompt, model, timeout, log=log)
    return call_claude_cli(prompt, model, timeout=timeout)


def _stderr(message: str) -> None:
    print(message, file=sys.stderr)


def is_retryable(exc: PodxError) -> bool:
    return getattr(exc, "retryable", True)


def call_with_retry(prompt: str, model: str, label: str = "", log=_stderr) -> str:
    last: PodxError | None = None
    for attempt in range(RETRIES + 1):
        try:
            return call_model(prompt, model, log=log)
        except PodxError as exc:
            last = exc
            if not is_retryable(exc):
                raise
            if attempt < RETRIES:
                log(f"  {label}call failed ({exc.message}), retry {attempt + 1}/{RETRIES}...")
    assert last is not None
    raise last


def test_connection() -> str:
    """One tiny round trip, used by `podx settings --test` and the Settings panel."""
    return call_model("Reply with exactly: OK", DEFAULT_SUMMARIZE_MODEL)


# --------------------------------------------------------------------------
# Chunking
# --------------------------------------------------------------------------

@dataclass
class Chunk:
    index: int
    total: int
    text: str
    words: int


def split_paragraph_blocks(markdown_body: str) -> list[str]:
    """Split a markdown body into paragraph blocks on blank lines, dropping empties."""
    return [b.strip() for b in re.split(r"\n\s*\n", markdown_body) if b.strip()]


def chunk_paragraphs(blocks: list[str], max_words: int) -> list[Chunk]:
    """Group paragraphs into chunks of about max_words. Paragraphs are never split."""
    chunks: list[list[str]] = []
    current: list[str] = []
    current_words = 0
    for block in blocks:
        words = len(block.split())
        if current and current_words + words > max_words:
            chunks.append(current)
            current = []
            current_words = 0
        current.append(block)
        current_words += words
    if current:
        chunks.append(current)
    total = len(chunks)
    return [
        Chunk(index=i + 1, total=total, text="\n\n".join(c), words=sum(len(b.split()) for b in c))
        for i, c in enumerate(chunks)
    ]


def split_document(text: str) -> tuple[str, str]:
    """Split an exported transcript.md into (header, body)."""
    marker = "\n## Transcript\n"
    idx = text.find(marker)
    if idx == -1:
        # A bare body with no header is also accepted.
        return "", text.strip()
    header = text[:idx].strip()
    body = text[idx + len(marker) :].strip()
    return header, body


# --------------------------------------------------------------------------
# Prompts
# --------------------------------------------------------------------------

LANGUAGE_NAMES = {
    "en": "English",
    "zh": "Simplified Chinese",
    "zh-hans": "Simplified Chinese",
    "zh-hant": "Traditional Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "pt": "Portuguese",
    "it": "Italian",
    "ru": "Russian",
    "hi": "Hindi",
    "ar": "Arabic",
}


def language_name(code: str) -> str:
    return LANGUAGE_NAMES.get((code or "").lower(), code)


def source_language(header: str) -> str:
    """The transcript's language, from the `- **Language:** xx` line export writes."""
    m = re.search(r"^- \*\*Language:\*\*\s*([A-Za-z-]+)", header or "", re.M)
    return m.group(1).lower() if m else "en"


def _same_language(a: str, b: str) -> bool:
    # Compare primary subtags only, so en and en-US count as the same language.
    return (a or "").split("-")[0].lower() == (b or "").split("-")[0].lower()


def _original_names_rule(source_lang: str, target_lang: str) -> str:
    """Ask for original names in parentheses only when the output is in another language.

    The point is to keep a searchable original ("Francis Fukuyama") next to a translated
    name. When the output language is the transcript's own language the "translation" is
    the name itself, and the rule just produces "Fukuyama (Fukuyama)".
    """
    if _same_language(source_lang, target_lang):
        return ""
    return "The first time a person, company, organisation or technical term appears, put its original name in parentheses after it."


def translate_prompt(chunk: Chunk, to_lang: str, title: str = "", source_lang: str = "en") -> str:
    target = language_name(to_lang)
    context = f"Podcast: {title}\n" if title else ""
    rules = [
        "Translate paragraph by paragraph. The number and order of paragraphs must match the source exactly.",
        "Keep each paragraph's `**[HH:MM:SS] SPEAKER_x:**` prefix byte for byte. Translate only the text after the prefix.",
        _original_names_rule(source_lang, to_lang),
        "Do not add commentary, notes, headings, preamble or closing remarks.",
        "Separate paragraphs with a single blank line.",
        "Output the translation directly, not wrapped in a code block.",
    ]
    numbered = "\n".join(f"{i}. {r}" for i, r in enumerate([r for r in rules if r], 1))
    return f"""You are a professional podcast transcript translator. Translate the \
transcript excerpt below into {target}.

{context}Follow these rules exactly:
{numbered}

This is chunk {chunk.index} of {chunk.total}. Source text:

{chunk.text}"""


def _names_bullet(source_lang: str, target_lang: str) -> str:
    rule = _original_names_rule(source_lang, target_lang)
    return f"- {rule}\n" if rule else ""


def _summary_structure(style: str) -> str:
    sections = [
        "1. One-sentence overview",
        "2. Key points (5-10 of them, each ending with the matching `[HH:MM:SS]` timestamp)",
    ]
    if style != "brief":
        sections += [
            "3. Key arguments, figures and quotes (omit the whole section if there are none)",
            "4. Open questions and action items (omit the whole section if there are none)",
        ]
    return "\n".join(sections)


def summarize_prompt(
    text: str, lang: str, style: str, title: str = "", source_lang: str = "en"
) -> str:
    target = language_name(lang)
    context = f"Podcast: {title}\n\n" if title else ""
    return f"""You are an experienced podcast editor. Write a summary of the episode \
transcript below in {target}.

{context}Structure the output with markdown level-2 headings, in exactly this order:
{_summary_structure(style)}

Requirements:
- Write every timestamp as `[HH:MM:SS]`, taken from the paragraph prefixes in the source. Never invent one.
{_names_bullet(source_lang, lang)}- Output only the summary itself: no preamble, no closing remarks, no code block.

Transcript:

{text}"""


def map_summary_prompt(chunk: Chunk, lang: str, title: str = "") -> str:
    target = language_name(lang)
    context = f"Podcast: {title}\n\n" if title else ""
    return f"""You are taking section notes on a long podcast episode. This is section \
{chunk.index} of {chunk.total}.

{context}In {target}, list the key points from this section, one per line, each starting \
with `- ` and ending with the matching `[HH:MM:SS]` timestamp (taken from the paragraph \
prefixes in the source; never invent one). Output only the list: no heading, no preamble, \
no code block.

Transcript section:

{chunk.text}"""


def reduce_summary_prompt(
    notes: str, lang: str, style: str, title: str = "", source_lang: str = "en"
) -> str:
    target = language_name(lang)
    context = f"Podcast: {title}\n\n" if title else ""
    return f"""Below are section notes for one podcast episode, in chronological order. \
Merge them into a single {target} summary.

{context}Structure the output with markdown level-2 headings, in exactly this order:
{_summary_structure(style)}

Requirements:
- Merge duplicates. Keep the `[HH:MM:SS]` timestamps from the notes and never invent new ones.
{_names_bullet(source_lang, lang)}- Output only the summary itself: no preamble, no closing remarks, no code block.

Section notes:

{notes}"""


def strip_code_fence(text: str) -> str:
    """Remove a ```markdown wrapper, but only when it wraps the entire response."""
    s = text.strip()
    if not s.startswith("```"):
        return s
    lines = s.splitlines()
    if len(lines) >= 2 and lines[-1].strip().startswith("```"):
        return "\n".join(lines[1:-1]).strip()
    return s


def extract_prefixes(markdown_body: str) -> list[str]:
    """Collect each paragraph's `**[HH:MM:SS] SPEAKER_x:**` prefix, to check a translation."""
    out = []
    for block in split_paragraph_blocks(markdown_body):
        m = PREFIX_RE.match(block)
        out.append(m.group(0).strip() if m else "")
    return out


# --------------------------------------------------------------------------
# Timestamp repair: models occasionally emit an [HH:MM:SS] not in the source
# --------------------------------------------------------------------------

TIMESTAMP_RE = re.compile(r"\[(\d{2}):(\d{2}):(\d{2})\]")
SNAP_TOLERANCE = 90.0  # seconds


def _ts_to_seconds(text: str) -> int:
    h, m, s = text.split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)


def _seconds_to_ts(total: int) -> str:
    h, rem = divmod(int(total), 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def snap_timestamps(
    text: str, valid_seconds, tolerance: float = SNAP_TOLERANCE
) -> tuple[str, list[str]]:
    """Align every [HH:MM:SS] in the output onto a real paragraph start time.

    Exact hits are left alone; anything within `tolerance` seconds snaps to the nearest
    real start time; anything further out is kept verbatim and reported back so the
    caller can warn the user.
    """
    valid = sorted({int(v) for v in valid_seconds})
    if not valid:
        return text, []

    valid_set = set(valid)
    unmatched: list[str] = []

    def replace(match: re.Match) -> str:
        original = match.group(0)
        seconds = _ts_to_seconds(original[1:-1])
        if seconds in valid_set:
            return original
        nearest = min(valid, key=lambda v: abs(v - seconds))
        if abs(nearest - seconds) <= tolerance:
            return f"[{_seconds_to_ts(nearest)}]"
        if original not in unmatched:
            unmatched.append(original)
        return original

    return TIMESTAMP_RE.sub(replace, text), unmatched


def paragraph_start_seconds(markdown_body: str) -> list[int]:
    """The set of legitimate timestamps: every paragraph prefix time, in seconds."""
    out: list[int] = []
    for block in split_paragraph_blocks(markdown_body):
        m = PREFIX_RE.match(block)
        if not m:
            continue
        ts = TIMESTAMP_RE.search(m.group(0))
        if ts:
            out.append(_ts_to_seconds(ts.group(0)[1:-1]))
    return out
