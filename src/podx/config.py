"""User configuration: `~/.config/podx/config.json`.

Stores which AI provider to use and, for the API providers, the key for each one.
The file is always written with mode 0600 because it can hold API keys.

Three providers ("portals") are supported, all called over their HTTP APIs:

* ``anthropic``   - Claude API, billed per token
* ``gemini``      - Google Gemini API, billed per token
* ``openai``      - OpenAI API, billed per token

Keys are never bundled with podx: every user supplies their own, and they are only
ever read from this config file or from the environment.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

PROVIDER_ANTHROPIC = "anthropic"
PROVIDER_GEMINI = "gemini"
PROVIDER_OPENAI = "openai"

PROVIDERS = (
    PROVIDER_ANTHROPIC,
    PROVIDER_GEMINI,
    PROVIDER_OPENAI,
)

#: Every provider authenticates with an API key.
KEYED_PROVIDERS = PROVIDERS

PROVIDER_LABELS = {
    PROVIDER_ANTHROPIC: "Claude API (Anthropic API key)",
    PROVIDER_GEMINI: "Gemini API (Google AI Studio key)",
    PROVIDER_OPENAI: "OpenAI API (OpenAI API key)",
}

#: Where each provider looks for a key in the environment, in priority order.
ENV_KEYS = {
    PROVIDER_ANTHROPIC: ("ANTHROPIC_API_KEY",),
    PROVIDER_GEMINI: ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    PROVIDER_OPENAI: ("OPENAI_API_KEY",),
}

#: Where to get a key, shown in the UI next to each provider.
KEY_CONSOLE_URLS = {
    PROVIDER_ANTHROPIC: "https://console.anthropic.com/settings/keys",
    PROVIDER_GEMINI: "https://aistudio.google.com/apikey",
    PROVIDER_OPENAI: "https://platform.openai.com/api-keys",
}

DEFAULT_PROVIDER = PROVIDER_ANTHROPIC

# The language summaries are written in unless a run asks for another one.
DEFAULT_SUMMARY_LANG = "en"
_LANG_CODE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$")

# Legacy config files used {"backend": "cli"|"api", "api_key": "..."}. podx used to
# drive the Claude Code CLI as well ("claude-cli"); that now means the Claude API.
_LEGACY_BACKENDS = {"cli": PROVIDER_ANTHROPIC, "api": PROVIDER_ANTHROPIC}
_LEGACY_PROVIDERS = {"claude-cli": PROVIDER_ANTHROPIC}


def config_dir() -> Path:
    return Path.home() / ".config" / "podx"


def config_path() -> Path:
    return config_dir() / "config.json"


def _blank() -> dict:
    return {
        # Empty means "the user has never chosen one", which lets podx pick whichever
        # provider is actually usable on this Mac. See llm.active_provider().
        "provider": "",
        "api_keys": {p: "" for p in KEYED_PROVIDERS},
        "models": {},
        "output_root": "",
        "summary_lang": DEFAULT_SUMMARY_LANG,
    }


def _coerce(raw: dict) -> dict:
    """Normalise a parsed config file, tolerating anything malformed."""
    data = _blank()

    provider = str(raw.get("provider") or "").strip().lower()
    provider = _LEGACY_PROVIDERS.get(provider, provider)
    if provider in PROVIDERS:
        data["provider"] = provider
    else:
        # Migrate the old two-backend layout.
        legacy = str(raw.get("backend") or "").strip().lower()
        if legacy in _LEGACY_BACKENDS:
            data["provider"] = _LEGACY_BACKENDS[legacy]

    keys = raw.get("api_keys")
    if isinstance(keys, dict):
        for name in KEYED_PROVIDERS:
            value = keys.get(name)
            if isinstance(value, str):
                data["api_keys"][name] = value.strip()

    # Migrate the old single top-level api_key, which was always Anthropic's.
    legacy_key = raw.get("api_key")
    if isinstance(legacy_key, str) and legacy_key.strip():
        if not data["api_keys"].get(PROVIDER_ANTHROPIC):
            data["api_keys"][PROVIDER_ANTHROPIC] = legacy_key.strip()

    models = raw.get("models")
    if isinstance(models, dict):
        for name in PROVIDERS:
            value = models.get(name)
            if isinstance(value, str) and value.strip():
                data["models"][name] = value.strip()
        # A model pinned for the old CLI provider carries over when it is a full
        # Claude model id; the CLI's short aliases (haiku, sonnet) mean nothing to the API.
        legacy_model = models.get("claude-cli")
        if (
            isinstance(legacy_model, str)
            and legacy_model.strip().startswith("claude-")
            and PROVIDER_ANTHROPIC not in data["models"]
        ):
            data["models"][PROVIDER_ANTHROPIC] = legacy_model.strip()

    root = raw.get("output_root")
    if isinstance(root, str):
        data["output_root"] = root.strip()

    lang = raw.get("summary_lang")
    if isinstance(lang, str) and _LANG_CODE.match(lang.strip()):
        data["summary_lang"] = lang.strip().lower()

    return data


def load() -> dict:
    """Read the config; a missing or broken file falls back to defaults."""
    try:
        raw = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _blank()
    if not isinstance(raw, dict):
        return _blank()
    return _coerce(raw)


def save(data: dict) -> Path:
    """Write atomically and tighten permissions to 0600."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, stat.S_IRWXU)  # 0700
    except OSError:
        pass

    payload = _coerce(data if isinstance(data, dict) else {})
    tmp = path.with_suffix(".json.tmp")
    # Create the file 0600 before writing so the key is never briefly world-readable.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(tmp, path)
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # 0600
    except OSError:
        pass
    return path


def stored_provider() -> str:
    """The provider the user explicitly chose, or "" if they never have."""
    return load()["provider"]


def provider() -> str:
    """The chosen provider, falling back to the default when none was chosen.

    Most callers want llm.active_provider() instead: it also takes into account which
    providers have a key, so someone with only OPENAI_API_KEY set still works.
    """
    return load()["provider"] or DEFAULT_PROVIDER


def api_key(name: str | None = None) -> str:
    """The key for a provider: config file first, then the environment."""
    data = load()
    name = name or data["provider"]
    if name not in KEYED_PROVIDERS:
        return ""
    stored = (data["api_keys"].get(name) or "").strip()
    if stored:
        return stored
    for var in ENV_KEYS.get(name, ()):
        value = os.environ.get(var, "").strip()
        if value:
            return value
    return ""


def api_key_source(name: str | None = None) -> str | None:
    """Where the key came from: ``config``, ``env:VAR``, or None."""
    data = load()
    name = name or data["provider"]
    if name not in KEYED_PROVIDERS:
        return None
    if (data["api_keys"].get(name) or "").strip():
        return "config"
    for var in ENV_KEYS.get(name, ()):
        if os.environ.get(var, "").strip():
            return f"env:{var}"
    return None


def mask(key: str) -> str:
    """Display form for a key. The full value is never shown or returned to the UI."""
    key = (key or "").strip()
    if not key:
        return "(not set)"
    if len(key) <= 12:
        return key[:3] + "…"
    return f"{key[:7]}…{key[-4:]}"


def model_override(name: str | None = None) -> str:
    """A pinned model id for this provider, if the user set one."""
    data = load()
    name = name or data["provider"]
    return (data["models"].get(name) or "").strip()


def set_provider(name: str) -> dict:
    if name not in PROVIDERS:
        raise ValueError(f"Provider must be one of: {', '.join(PROVIDERS)}.")
    data = load()
    data["provider"] = name
    save(data)
    return data


def set_api_key(key: str, name: str | None = None) -> dict:
    data = load()
    name = name or data["provider"]
    if name not in KEYED_PROVIDERS:
        raise ValueError(f"Provider must be one of: {', '.join(KEYED_PROVIDERS)}.")
    data["api_keys"][name] = (key or "").strip()
    save(data)
    return data


def clear_api_key(name: str | None = None) -> dict:
    return set_api_key("", name)


def set_model(model: str, name: str | None = None) -> dict:
    """Pin a model id for one provider; an empty value clears the override."""
    data = load()
    name = name or data["provider"]
    if name not in PROVIDERS:
        raise ValueError(f"Provider must be one of: {', '.join(PROVIDERS)}.")
    model = (model or "").strip()
    if model:
        data["models"][name] = model
    else:
        data["models"].pop(name, None)
    save(data)
    return data


def set_output_root(path: str) -> dict:
    data = load()
    data["output_root"] = (path or "").strip()
    save(data)
    return data


def summary_lang() -> str:
    """The saved summary language, English unless the user chose another."""
    return load().get("summary_lang") or DEFAULT_SUMMARY_LANG


def set_summary_lang(code: str) -> dict:
    code = (code or "").strip().lower()
    if not _LANG_CODE.match(code):
        raise ValueError(f"Not a language code: {code!r}. Use something like en or zh.")
    data = load()
    data["summary_lang"] = code
    save(data)
    return data
