"""AI providers: claude binary probing, subprocess environment, config, HTTP backends.

The three API providers are exercised against a fake urlopen, so no network is used
and no API key is ever needed to run the tests.
"""

import io
import json
import os
import stat
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401

from podx import EXIT_LLM, PodxError
from podx import config, llm


def make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    path.chmod(0o755)
    return path


# --------------------------------------------------------------------------
# A1: probing for the claude executable
# --------------------------------------------------------------------------

class TestClaudeBinaryProbe(unittest.TestCase):
    def setUp(self):
        llm.reset_binary_cache()
        self.addCleanup(llm.reset_binary_cache)

    def test_which_wins_when_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            found = make_executable(Path(tmp) / "claude")
            with mock.patch.object(llm.shutil, "which", return_value=str(found)):
                self.assertEqual(llm.find_claude_binary(), str(found))

    def test_falls_back_to_known_locations(self):
        """When which() finds nothing (a .app's PATH), fall back to fixed locations."""
        with tempfile.TemporaryDirectory() as tmp:
            target = make_executable(Path(tmp) / "local" / "bin" / "claude")
            with mock.patch.object(llm.shutil, "which", return_value=None), mock.patch.object(
                llm, "CLI_SEARCH_PATHS", ("/definitely/not/here/claude", str(target))
            ):
                self.assertEqual(llm.find_claude_binary(), str(target))
                self.assertEqual(llm.claude_binary(), str(target))

    def test_probe_order_first_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = make_executable(Path(tmp) / "a" / "claude")
            second = make_executable(Path(tmp) / "b" / "claude")
            with mock.patch.object(llm.shutil, "which", return_value=None), mock.patch.object(
                llm, "CLI_SEARCH_PATHS", (str(first), str(second))
            ):
                self.assertEqual(llm.find_claude_binary(), str(first))

    def test_non_executable_file_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "claude"
            plain.write_text("not executable", encoding="utf-8")
            plain.chmod(0o644)
            with mock.patch.object(llm.shutil, "which", return_value=None), mock.patch.object(
                llm, "CLI_SEARCH_PATHS", (str(plain),)
            ):
                self.assertIsNone(llm.find_claude_binary())

    def test_none_found_raises_podx_error(self):
        with mock.patch.object(llm.shutil, "which", return_value=None), mock.patch.object(
            llm, "CLI_SEARCH_PATHS", ("/nope/claude",)
        ):
            with self.assertRaises(PodxError) as ctx:
                llm.claude_binary()
        self.assertEqual(ctx.exception.code, EXIT_LLM)
        self.assertFalse(ctx.exception.retryable)

    def test_result_is_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = make_executable(Path(tmp) / "claude")
            with mock.patch.object(llm.shutil, "which", return_value=str(target)) as which:
                llm.claude_binary()
                llm.claude_binary()
                self.assertEqual(which.call_count, 1)


# --------------------------------------------------------------------------
# A2: the subprocess environment
# --------------------------------------------------------------------------

class TestSubprocessEnv(unittest.TestCase):
    def test_path_prefixed(self):
        env = llm.subprocess_env({"PATH": "/usr/bin:/bin", "HOME": "/tmp/h", "USER": "u"})
        parts = env["PATH"].split(os.pathsep)
        expected = [str(Path(p).expanduser()) for p in llm.PATH_PREFIX]
        self.assertEqual(parts[: len(expected)], expected)
        # The original entries survive, after the prefix.
        self.assertIn("/usr/bin", parts)
        self.assertLess(parts.index(expected[0]), parts.index("/usr/bin"))

    def test_app_launch_path_is_fixed(self):
        """This is exactly the PATH a .app gets, and it has to be topped up."""
        env = llm.subprocess_env({"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"})
        self.assertIn(str(Path("~/.local/bin").expanduser()), env["PATH"].split(os.pathsep))

    def test_no_duplicate_entries(self):
        first = str(Path(llm.PATH_PREFIX[0]).expanduser())
        env = llm.subprocess_env({"PATH": f"{first}:/usr/bin"})
        self.assertEqual(env["PATH"].split(os.pathsep).count(first), 1)

    def test_home_filled_in(self):
        env = llm.subprocess_env({"PATH": "/usr/bin"})
        self.assertEqual(env["HOME"], str(Path.home()))

    def test_user_filled_in(self):
        env = llm.subprocess_env({"PATH": "/usr/bin", "HOME": "/tmp/h"})
        self.assertTrue(env.get("USER"))

    def test_existing_home_user_preserved(self):
        env = llm.subprocess_env({"PATH": "/usr/bin", "HOME": "/tmp/keep", "USER": "keepme"})
        self.assertEqual(env["HOME"], "/tmp/keep")
        self.assertEqual(env["USER"], "keepme")

    def test_empty_path_still_gets_prefix(self):
        env = llm.subprocess_env({})
        self.assertIn(
            str(Path(llm.PATH_PREFIX[0]).expanduser()), env["PATH"].split(os.pathsep)
        )


# --------------------------------------------------------------------------
# B1: the config file
# --------------------------------------------------------------------------

ALL_ENV_VARS = [var for names in config.ENV_KEYS.values() for var in names]


class TempHomeTestCase(unittest.TestCase):
    """Point HOME at a temp directory so the user's real ~/.config/podx is untouched."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(Path, "home", staticmethod(lambda: self.home))
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for var in ALL_ENV_VARS:
            os.environ.pop(var, None)


class TestConfig(TempHomeTestCase):
    def test_defaults_when_missing(self):
        data = config.load()
        self.assertEqual(data["provider"], "", "a fresh install has chosen nothing yet")
        self.assertEqual(config.provider(), config.PROVIDER_CLAUDE_CLI)
        self.assertEqual(config.api_key(config.PROVIDER_ANTHROPIC), "")

    def test_save_and_load_roundtrip(self):
        config.set_provider(config.PROVIDER_GEMINI)
        config.set_api_key("test-gemini-key", config.PROVIDER_GEMINI)
        data = config.load()
        self.assertEqual(data["provider"], config.PROVIDER_GEMINI)
        self.assertEqual(data["api_keys"][config.PROVIDER_GEMINI], "test-gemini-key")

    def test_keys_are_kept_per_provider(self):
        config.set_api_key("key-a", config.PROVIDER_ANTHROPIC)
        config.set_api_key("key-o", config.PROVIDER_OPENAI)
        self.assertEqual(config.api_key(config.PROVIDER_ANTHROPIC), "key-a")
        self.assertEqual(config.api_key(config.PROVIDER_OPENAI), "key-o")
        self.assertEqual(config.api_key(config.PROVIDER_GEMINI), "")

    def test_file_mode_is_0600(self):
        path = config.set_api_key("secret", config.PROVIDER_OPENAI) and config.config_path()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_dir_created(self):
        config.set_provider(config.PROVIDER_OPENAI)
        self.assertTrue(config.config_dir().is_dir())

    def test_corrupt_file_falls_back_to_defaults(self):
        config.config_dir().mkdir(parents=True, exist_ok=True)
        config.config_path().write_text("{not json", encoding="utf-8")
        self.assertEqual(config.provider(), config.PROVIDER_CLAUDE_CLI)

    def test_unknown_provider_in_file_falls_back(self):
        config.config_dir().mkdir(parents=True, exist_ok=True)
        config.config_path().write_text('{"provider": "hal9000"}', encoding="utf-8")
        self.assertEqual(config.provider(), config.PROVIDER_CLAUDE_CLI)
        self.assertEqual(config.stored_provider(), "")

    def test_a_saved_choice_is_recorded_as_chosen(self):
        self.assertEqual(config.stored_provider(), "")
        config.set_provider(config.PROVIDER_OPENAI)
        self.assertEqual(config.stored_provider(), config.PROVIDER_OPENAI)

    def test_set_provider_validates(self):
        with self.assertRaises(ValueError):
            config.set_provider("nope")

    def test_claude_cli_takes_no_key(self):
        with self.assertRaises(ValueError):
            config.set_api_key("x", config.PROVIDER_CLAUDE_CLI)

    def test_env_key_used_when_config_empty(self):
        os.environ["GEMINI_API_KEY"] = "from-env"
        self.assertEqual(config.api_key(config.PROVIDER_GEMINI), "from-env")
        self.assertEqual(config.api_key_source(config.PROVIDER_GEMINI), "env:GEMINI_API_KEY")

    def test_second_env_var_is_a_fallback(self):
        os.environ["GOOGLE_API_KEY"] = "google-key"
        self.assertEqual(config.api_key(config.PROVIDER_GEMINI), "google-key")

    def test_config_key_beats_env(self):
        os.environ["OPENAI_API_KEY"] = "from-env"
        config.set_api_key("from-config", config.PROVIDER_OPENAI)
        self.assertEqual(config.api_key(config.PROVIDER_OPENAI), "from-config")
        self.assertEqual(config.api_key_source(config.PROVIDER_OPENAI), "config")

    def test_clear_api_key(self):
        config.set_api_key("x", config.PROVIDER_ANTHROPIC)
        config.clear_api_key(config.PROVIDER_ANTHROPIC)
        self.assertEqual(config.api_key(config.PROVIDER_ANTHROPIC), "")
        self.assertIsNone(config.api_key_source(config.PROVIDER_ANTHROPIC))

    def test_mask_never_reveals_full_key(self):
        secret = "sk-ant-supersecretvalue1234567890"
        masked = config.mask(secret)
        self.assertNotIn(secret, masked)
        self.assertTrue(masked.startswith("sk-ant-"))
        self.assertTrue(masked.endswith("7890"))
        self.assertEqual(config.mask(""), "(not set)")

    def test_model_override_roundtrip(self):
        config.set_model("gpt-4o", config.PROVIDER_OPENAI)
        self.assertEqual(config.model_override(config.PROVIDER_OPENAI), "gpt-4o")
        config.set_model("", config.PROVIDER_OPENAI)
        self.assertEqual(config.model_override(config.PROVIDER_OPENAI), "")

    def test_output_root_roundtrip(self):
        config.set_output_root("~/Podcasts")
        self.assertEqual(config.load()["output_root"], "~/Podcasts")


class TestLegacyConfigMigration(TempHomeTestCase):
    """Config files written by the two-backend version must keep working."""

    def _write(self, payload):
        config.config_dir().mkdir(parents=True, exist_ok=True)
        config.config_path().write_text(json.dumps(payload), encoding="utf-8")

    def test_legacy_cli_backend(self):
        self._write({"backend": "cli", "api_key": ""})
        self.assertEqual(config.provider(), config.PROVIDER_CLAUDE_CLI)

    def test_legacy_api_backend_becomes_anthropic(self):
        self._write({"backend": "api", "api_key": "sk-ant-legacy"})
        self.assertEqual(config.provider(), config.PROVIDER_ANTHROPIC)
        self.assertEqual(config.api_key(config.PROVIDER_ANTHROPIC), "sk-ant-legacy")

    def test_legacy_key_does_not_overwrite_a_new_one(self):
        self._write(
            {"backend": "api", "api_key": "old", "api_keys": {"anthropic": "new"}}
        )
        self.assertEqual(config.api_key(config.PROVIDER_ANTHROPIC), "new")


# --------------------------------------------------------------------------
# B2: model tiers
# --------------------------------------------------------------------------

class TestModelResolution(TempHomeTestCase):
    def test_tiers_map_per_provider(self):
        self.assertEqual(
            llm.resolve_model("balanced", config.PROVIDER_ANTHROPIC), "claude-sonnet-5"
        )
        self.assertEqual(
            llm.resolve_model("balanced", config.PROVIDER_GEMINI), "gemini-2.5-flash"
        )
        self.assertEqual(llm.resolve_model("balanced", config.PROVIDER_OPENAI), "gpt-5")
        self.assertEqual(
            llm.resolve_model("balanced", config.PROVIDER_CLAUDE_CLI), "sonnet"
        )

    def test_vendor_aliases_fold_onto_tiers(self):
        self.assertEqual(llm.resolve_model("sonnet", config.PROVIDER_OPENAI), "gpt-5")
        self.assertEqual(llm.resolve_model("haiku", config.PROVIDER_OPENAI), "gpt-5-mini")
        self.assertEqual(
            llm.resolve_model("opus", config.PROVIDER_GEMINI), "gemini-2.5-pro"
        )

    def test_case_insensitive(self):
        self.assertEqual(llm.resolve_model("BALANCED", config.PROVIDER_OPENAI), "gpt-5")

    def test_unknown_model_id_passes_through(self):
        self.assertEqual(
            llm.resolve_model("gpt-4.1-mini", config.PROVIDER_OPENAI), "gpt-4.1-mini"
        )
        self.assertEqual(
            llm.resolve_model("claude-opus-4-1", config.PROVIDER_ANTHROPIC),
            "claude-opus-4-1",
        )

    def test_user_override_wins_over_the_tier_default(self):
        config.set_model("gemini-3-experimental", config.PROVIDER_GEMINI)
        self.assertEqual(
            llm.resolve_model("balanced", config.PROVIDER_GEMINI), "gemini-3-experimental"
        )

    def test_override_does_not_clobber_an_explicit_model_id(self):
        config.set_model("gpt-4o", config.PROVIDER_OPENAI)
        self.assertEqual(llm.resolve_model("o3-mini", config.PROVIDER_OPENAI), "o3-mini")


# --------------------------------------------------------------------------
# C: the HTTP providers, against a fake urlopen
# --------------------------------------------------------------------------

class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def fake_urlopen(payload, capture=None):
    """Return a urlopen stand-in that yields `payload` and records the request."""

    def _open(request, timeout=None):
        if capture is not None:
            capture.append(
                {
                    "url": request.full_url,
                    "headers": {k.lower(): v for k, v in request.headers.items()},
                    "body": json.loads(request.data.decode("utf-8")),
                    "timeout": timeout,
                }
            )
        return FakeResponse(json.dumps(payload).encode("utf-8"))

    return _open


def http_error(status, body=None):
    def _open(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            status,
            "error",
            {},
            io.BytesIO(json.dumps(body or {"error": {"message": "boom"}}).encode()),
        )

    return _open


class ProviderTestCase(TempHomeTestCase):
    provider = None
    key = "test-key"

    def setUp(self):
        super().setUp()
        if self.provider:
            config.set_provider(self.provider)
            config.set_api_key(self.key, self.provider)


class TestAnthropicProvider(ProviderTestCase):
    provider = config.PROVIDER_ANTHROPIC
    ok = {"content": [{"type": "text", "text": "hello"}], "stop_reason": "end_turn"}

    def test_request_shape(self):
        seen = []
        with mock.patch("urllib.request.urlopen", fake_urlopen(self.ok, seen)):
            self.assertEqual(llm.call_model("prompt", "balanced"), "hello")
        req = seen[0]
        self.assertEqual(req["url"], llm.ANTHROPIC_URL)
        self.assertEqual(req["headers"]["x-api-key"], self.key)
        self.assertEqual(req["headers"]["anthropic-version"], llm.ANTHROPIC_VERSION)
        self.assertEqual(req["body"]["model"], "claude-sonnet-5")
        self.assertEqual(req["body"]["messages"], [{"role": "user", "content": "prompt"}])

    def test_non_text_blocks_ignored(self):
        payload = {"content": [{"type": "thinking", "text": "x"}, {"type": "text", "text": "y"}]}
        with mock.patch("urllib.request.urlopen", fake_urlopen(payload)):
            self.assertEqual(llm.call_model("p", "balanced"), "y")

    def test_refusal_is_not_retryable(self):
        payload = {"content": [], "stop_reason": "refusal"}
        with mock.patch("urllib.request.urlopen", fake_urlopen(payload)):
            with self.assertRaises(PodxError) as ctx:
                llm.call_model("p", "balanced")
        self.assertFalse(ctx.exception.retryable)

    def test_max_tokens_warns_but_returns_text(self):
        payload = {"content": [{"type": "text", "text": "cut"}], "stop_reason": "max_tokens"}
        lines = []
        with mock.patch("urllib.request.urlopen", fake_urlopen(payload)):
            self.assertEqual(llm.call_model("p", "balanced", log=lines.append), "cut")
        self.assertTrue(any("output limit" in line for line in lines))

    def test_empty_text_is_an_error(self):
        with mock.patch("urllib.request.urlopen", fake_urlopen({"content": []})):
            with self.assertRaises(PodxError):
                llm.call_model("p", "balanced")

    def test_missing_key(self):
        config.clear_api_key(self.provider)
        with self.assertRaises(PodxError) as ctx:
            llm.call_model("p", "balanced")
        self.assertFalse(ctx.exception.retryable)
        self.assertIn("Settings", ctx.exception.message)


class TestOpenAIProvider(ProviderTestCase):
    provider = config.PROVIDER_OPENAI
    ok = {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}

    def test_request_shape(self):
        seen = []
        with mock.patch("urllib.request.urlopen", fake_urlopen(self.ok, seen)):
            self.assertEqual(llm.call_model("prompt", "balanced"), "hi")
        req = seen[0]
        self.assertEqual(req["url"], llm.OPENAI_URL)
        self.assertEqual(req["headers"]["authorization"], f"Bearer {self.key}")
        self.assertEqual(req["body"]["model"], "gpt-5")
        # Reasoning models reject these, so they must not be sent.
        self.assertNotIn("max_tokens", req["body"])
        self.assertNotIn("temperature", req["body"])

    def test_length_finish_warns(self):
        payload = {"choices": [{"message": {"content": "cut"}, "finish_reason": "length"}]}
        lines = []
        with mock.patch("urllib.request.urlopen", fake_urlopen(payload)):
            self.assertEqual(llm.call_model("p", "balanced", log=lines.append), "cut")
        self.assertTrue(any("output limit" in line for line in lines))

    def test_content_filter_is_not_retryable(self):
        payload = {"choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}]}
        with mock.patch("urllib.request.urlopen", fake_urlopen(payload)):
            with self.assertRaises(PodxError) as ctx:
                llm.call_model("p", "balanced")
        self.assertFalse(ctx.exception.retryable)

    def test_no_choices_is_an_error(self):
        with mock.patch("urllib.request.urlopen", fake_urlopen({"choices": []})):
            with self.assertRaises(PodxError):
                llm.call_model("p", "balanced")


class TestGeminiProvider(ProviderTestCase):
    provider = config.PROVIDER_GEMINI
    ok = {
        "candidates": [
            {"content": {"parts": [{"text": "guten tag"}]}, "finishReason": "STOP"}
        ]
    }

    def test_request_shape(self):
        seen = []
        with mock.patch("urllib.request.urlopen", fake_urlopen(self.ok, seen)):
            self.assertEqual(llm.call_model("prompt", "balanced"), "guten tag")
        req = seen[0]
        self.assertIn("gemini-2.5-flash:generateContent", req["url"])
        self.assertEqual(req["headers"]["x-goog-api-key"], self.key)
        self.assertEqual(
            req["body"]["contents"], [{"role": "user", "parts": [{"text": "prompt"}]}]
        )
        # A capped budget on a thinking model can return a candidate with no text.
        self.assertNotIn("generationConfig", req["body"])

    def test_parts_are_joined(self):
        payload = {"candidates": [{"content": {"parts": [{"text": "a"}, {"text": "b"}]}}]}
        with mock.patch("urllib.request.urlopen", fake_urlopen(payload)):
            self.assertEqual(llm.call_model("p", "balanced"), "ab")

    def test_prompt_block_is_not_retryable(self):
        payload = {"promptFeedback": {"blockReason": "SAFETY"}}
        with mock.patch("urllib.request.urlopen", fake_urlopen(payload)):
            with self.assertRaises(PodxError) as ctx:
                llm.call_model("p", "balanced")
        self.assertFalse(ctx.exception.retryable)

    def test_safety_finish_is_not_retryable(self):
        payload = {"candidates": [{"content": {"parts": []}, "finishReason": "SAFETY"}]}
        with mock.patch("urllib.request.urlopen", fake_urlopen(payload)):
            with self.assertRaises(PodxError) as ctx:
                llm.call_model("p", "balanced")
        self.assertFalse(ctx.exception.retryable)

    def test_model_id_is_url_encoded(self):
        config.set_model("models/weird name", config.PROVIDER_GEMINI)
        seen = []
        with mock.patch("urllib.request.urlopen", fake_urlopen(self.ok, seen)):
            llm.call_model("p", "balanced")
        self.assertNotIn(" ", seen[0]["url"])


# --------------------------------------------------------------------------
# C2: HTTP status mapping, shared by all three API providers
# --------------------------------------------------------------------------

class TestHttpErrorMapping(ProviderTestCase):
    provider = config.PROVIDER_ANTHROPIC

    def _raises(self, status, body=None):
        with mock.patch("urllib.request.urlopen", http_error(status, body)):
            with self.assertRaises(PodxError) as ctx:
                llm.call_model("p", "balanced")
        return ctx.exception

    def test_401_is_not_retryable(self):
        exc = self._raises(401)
        self.assertFalse(exc.retryable)
        self.assertIn("key", exc.message.lower())

    def test_403_is_not_retryable(self):
        self.assertFalse(self._raises(403).retryable)

    def test_404_names_the_model_and_is_not_retryable(self):
        exc = self._raises(404)
        self.assertFalse(exc.retryable)
        self.assertIn("model", exc.message.lower())

    def test_429_is_retryable(self):
        self.assertTrue(self._raises(429).retryable)

    def test_500_is_retryable(self):
        self.assertTrue(self._raises(500).retryable)

    def test_400_is_not_retryable(self):
        self.assertFalse(self._raises(400).retryable)

    def test_message_from_the_body_is_surfaced(self):
        exc = self._raises(400, {"error": {"message": "max_tokens is too large"}})
        self.assertIn("max_tokens is too large", exc.message)

    def test_non_json_error_body_still_reports(self):
        def _open(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url, 502, "Bad Gateway", {}, io.BytesIO(b"<html>nope</html>")
            )

        with mock.patch("urllib.request.urlopen", _open):
            with self.assertRaises(PodxError) as ctx:
                llm.call_model("p", "balanced")
        self.assertIn("502", ctx.exception.message)

    def test_network_failure_is_retryable(self):
        def _open(request, timeout=None):
            raise urllib.error.URLError("no route to host")

        with mock.patch("urllib.request.urlopen", _open):
            with self.assertRaises(PodxError) as ctx:
                llm.call_model("p", "balanced")
        self.assertTrue(ctx.exception.retryable)

    def test_unreadable_response_is_an_error(self):
        def _open(request, timeout=None):
            return FakeResponse(b"not json at all")

        with mock.patch("urllib.request.urlopen", _open):
            with self.assertRaises(PodxError):
                llm.call_model("p", "balanced")


# --------------------------------------------------------------------------
# D: retry policy and dispatch
# --------------------------------------------------------------------------

class TestRetryPolicy(TempHomeTestCase):
    def test_non_retryable_fails_fast(self):
        calls = []

        def boom(prompt, model, timeout=llm.CALL_TIMEOUT, log=None):
            calls.append(1)
            raise PodxError("bad key", EXIT_LLM, retryable=False)

        with mock.patch.object(llm, "call_model", boom):
            with self.assertRaises(PodxError):
                llm.call_with_retry("p", "balanced", log=lambda _m: None)
        self.assertEqual(len(calls), 1)

    def test_retryable_retries_then_succeeds(self):
        calls = []

        def flaky(prompt, model, timeout=llm.CALL_TIMEOUT, log=None):
            calls.append(1)
            if len(calls) < 3:
                raise PodxError("rate limited", EXIT_LLM)
            return "done"

        with mock.patch.object(llm, "call_model", flaky):
            self.assertEqual(
                llm.call_with_retry("p", "balanced", log=lambda _m: None), "done"
            )
        self.assertEqual(len(calls), 3)

    def test_retries_are_bounded(self):
        calls = []

        def always(prompt, model, timeout=llm.CALL_TIMEOUT, log=None):
            calls.append(1)
            raise PodxError("still failing", EXIT_LLM)

        with mock.patch.object(llm, "call_model", always):
            with self.assertRaises(PodxError):
                llm.call_with_retry("p", "balanced", log=lambda _m: None)
        self.assertEqual(len(calls), llm.RETRIES + 1)


class TestDispatch(TempHomeTestCase):
    def test_default_provider_is_the_claude_cli(self):
        self.assertEqual(config.provider(), config.PROVIDER_CLAUDE_CLI)

    def test_dispatch_goes_to_the_cli_by_default(self):
        with mock.patch.object(llm, "call_claude_cli", return_value="from cli") as cli:
            self.assertEqual(llm.call_model("p", "balanced"), "from cli")
        cli.assert_called_once()

    def test_each_provider_reaches_its_own_caller(self):
        for name in config.KEYED_PROVIDERS:
            with self.subTest(provider=name):
                config.set_provider(name)
                config.set_api_key("k", name)
                with mock.patch.dict(
                    llm.API_CALLERS, {name: lambda *a, **k: f"from {name}"}
                ):
                    self.assertEqual(llm.call_model("p", "balanced"), f"from {name}")


# --------------------------------------------------------------------------
# F: a Mac with no Claude Code installed must still work
# --------------------------------------------------------------------------

class NoClaudeCodeTestCase(TempHomeTestCase):
    """Simulate a Mac where the claude CLI is nowhere to be found."""

    def setUp(self):
        super().setUp()
        llm.reset_binary_cache()
        self.addCleanup(llm.reset_binary_cache)
        which = mock.patch.object(llm.shutil, "which", return_value=None)
        which.start()
        self.addCleanup(which.stop)
        paths = mock.patch.object(llm, "CLI_SEARCH_PATHS", ("/nonexistent/claude",))
        paths.start()
        self.addCleanup(paths.stop)


class TestWithoutClaudeCode(NoClaudeCodeTestCase):
    def test_the_cli_provider_is_reported_as_not_ready(self):
        self.assertFalse(llm.provider_ready(config.PROVIDER_CLAUDE_CLI))
        self.assertEqual(llm.ready_providers(), [])

    def test_a_bare_install_still_falls_back_to_the_cli_provider(self):
        """Nothing is usable, but podx must still name a provider rather than crash."""
        self.assertEqual(llm.active_provider(), config.PROVIDER_CLAUDE_CLI)

    def test_an_api_key_in_the_environment_is_picked_up_automatically(self):
        os.environ["OPENAI_API_KEY"] = "sk-from-the-environment"
        self.assertEqual(llm.active_provider(), config.PROVIDER_OPENAI)
        self.assertEqual(llm.ready_providers(), [config.PROVIDER_OPENAI])

    def test_a_stored_key_is_picked_up_automatically(self):
        config.set_api_key("stored-gemini-key", config.PROVIDER_GEMINI)
        self.assertEqual(llm.active_provider(), config.PROVIDER_GEMINI)

    def test_an_explicit_choice_always_wins(self):
        """Nothing may switch under the user's feet once they have chosen."""
        config.set_provider(config.PROVIDER_ANTHROPIC)
        os.environ["OPENAI_API_KEY"] = "sk-from-the-environment"
        self.assertEqual(llm.active_provider(), config.PROVIDER_ANTHROPIC)

    def test_the_first_ready_provider_is_chosen_deterministically(self):
        os.environ["OPENAI_API_KEY"] = "sk-openai"
        os.environ["GEMINI_API_KEY"] = "gemini-key"
        # Declaration order in config.PROVIDERS decides, so this cannot flap.
        self.assertEqual(llm.active_provider(), config.PROVIDER_GEMINI)

    def test_ensure_ready_explains_how_to_fix_it(self):
        with self.assertRaises(PodxError) as ctx:
            llm.ensure_ready()
        message = ctx.exception.message
        self.assertFalse(ctx.exception.retryable)
        self.assertIn("not installed", message)
        self.assertIn("claude.com/claude-code", message)
        # Every alternative is spelled out as a command the user can run.
        for name in config.KEYED_PROVIDERS:
            self.assertIn(f"--provider {name}", message)

    def test_the_error_points_at_a_key_the_user_already_has(self):
        os.environ["OPENAI_API_KEY"] = "sk-already-here"
        config.set_provider(config.PROVIDER_CLAUDE_CLI)  # explicitly chosen, unusable
        with self.assertRaises(PodxError) as ctx:
            llm.ensure_ready()
        self.assertIn("You already have a key for openai", ctx.exception.message)
        self.assertIn("--provider openai", ctx.exception.message)

    def test_ensure_ready_passes_once_a_key_exists(self):
        config.set_api_key("k", config.PROVIDER_OPENAI)
        config.set_provider(config.PROVIDER_OPENAI)
        llm.ensure_ready()  # must not raise

    def test_a_missing_key_for_a_chosen_api_provider_is_explained(self):
        config.set_provider(config.PROVIDER_GEMINI)
        with self.assertRaises(PodxError) as ctx:
            llm.ensure_ready()
        self.assertIn("No API key set", ctx.exception.message)
        self.assertIn("aistudio.google.com", ctx.exception.message)

    def test_model_resolution_still_works_without_the_cli(self):
        config.set_api_key("k", config.PROVIDER_OPENAI)
        self.assertEqual(llm.resolve_model("balanced"), "gpt-5")


class TestExportNeedsNoProvider(NoClaudeCodeTestCase):
    """The core feature has to work with no AI provider at all."""

    def test_actions_module_imports_and_exposes_export(self):
        from podx import actions

        self.assertTrue(callable(actions.run_export))

    def test_run_export_never_consults_a_provider(self):
        import inspect

        from podx import actions

        source = inspect.getsource(actions.run_export)
        self.assertNotIn("llm.", source, "export must not depend on an AI provider")

    def test_translate_and_summarize_check_the_provider_first(self):
        """They must fail before the export, not after it."""
        import inspect

        from podx import actions

        for fn in (actions.run_translate, actions.run_summarize):
            with self.subTest(fn=fn.__name__):
                body = inspect.getsource(fn)
                ready = body.index("llm.ensure_ready()")
                export = body.index("ensure_transcript_md(")
                self.assertLess(ready, export, f"{fn.__name__} exports before checking")


# --------------------------------------------------------------------------
# E: no key material is ever committed
# --------------------------------------------------------------------------

class TestNoBundledSecrets(unittest.TestCase):
    """An open-source tool must never ship anybody's key."""

    SUSPICIOUS = ("sk-ant-api", "sk-proj-", "AIzaSy")

    def test_no_real_looking_keys_in_the_source(self):
        root = Path(__file__).resolve().parent.parent
        checked = 0
        for path in list(root.glob("src/**/*.py")) + list(root.glob("src/**/*.html")):
            text = path.read_text(encoding="utf-8")
            checked += 1
            for marker in self.SUSPICIOUS:
                self.assertNotIn(marker, text, f"{path.name} looks like it contains a key")
        self.assertGreater(checked, 0)


class TestSummaryLanguageSetting(TempHomeTestCase):
    """Summaries follow the language saved in Settings; English when nothing is saved."""

    def test_default_is_english(self):
        self.assertEqual(config.summary_lang(), "en")

    def test_saved_language_persists(self):
        config.set_summary_lang("zh")
        self.assertEqual(config.summary_lang(), "zh")
        self.assertEqual(config.load()["summary_lang"], "zh")

    def test_saving_other_settings_keeps_the_language(self):
        config.set_summary_lang("ja")
        config.set_output_root("/tmp/somewhere")
        self.assertEqual(config.summary_lang(), "ja")

    def test_rejects_garbage(self):
        with self.assertRaises(ValueError):
            config.set_summary_lang("chinese please")
        self.assertEqual(config.summary_lang(), "en")

    def test_a_hand_edited_bad_value_falls_back_to_english(self):
        config.config_path().parent.mkdir(parents=True, exist_ok=True)
        config.config_path().write_text('{"summary_lang": "!!"}', encoding="utf-8")
        self.assertEqual(config.summary_lang(), "en")
