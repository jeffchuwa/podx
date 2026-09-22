"""Server tests: a real ThreadingHTTPServer on a random port, with a fake job runner.

export is never actually run, because that would need the real database and cache.
"""

import json
import threading
import time
import unittest
import urllib.error
import urllib.request

import _bootstrap  # noqa: F401

from podx import jobs as jobs_mod
from podx import server


def request(url, *, method="GET", body=None, token=None, headers=None):
    """Return (status, headers, text). 4xx/5xx come back normally instead of raising."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    sent = {"Content-Type": "application/json"} if data else {}
    if token:
        sent[server.TOKEN_HEADER] = token
    sent.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=sent, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode("utf-8")


class ServerTestCase(unittest.TestCase):
    """Start a server whose worker thread uses an injected fake runner."""

    runner = staticmethod(lambda job: None)

    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.queue = server.build_server(port=0, runner=cls.runner)
        cls.port = cls.httpd.server_address[1]
        cls.token = cls.httpd.podx_token
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(
            target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.queue.stop()
        cls.thread.join(timeout=5)

    def url(self, path):
        return self.base + path


class TestStaticAndBasics(ServerTestCase):
    def test_index(self):
        status, headers, text = request(self.url("/"), token=self.token)
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertIn("podx", text)
        self.assertIn("Paste an Apple Podcasts episode link", text)

    def test_index_has_no_external_resources(self):
        _, _, text = request(self.url("/"), token=self.token)
        for marker in ("http://", "https://cdn", "<script src", "<link rel=\"stylesheet\""):
            self.assertNotIn(marker, text, f"the page must not load anything external: {marker}")

    def test_jobs_empty(self):
        status, headers, text = request(self.url("/api/jobs"), token=self.token)
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        self.assertIn("charset=utf-8", headers["Content-Type"])
        self.assertEqual(json.loads(text), [])

    def test_unknown_endpoint(self):
        status, _, text = request(self.url("/api/nope"), token=self.token)
        self.assertEqual(status, 404)
        self.assertIn("error", json.loads(text))

    def test_unknown_job(self):
        status, _, text = request(self.url("/api/jobs/deadbeef01"), token=self.token)
        self.assertEqual(status, 404)
        self.assertIn("No such job", json.loads(text)["error"])


class TestPathRestrictions(ServerTestCase):
    def test_file_outside_output_root_is_403(self):
        status, _, text = request(self.url("/api/file?path=/etc/passwd"), token=self.token)
        self.assertEqual(status, 403)
        error = json.loads(text)["error"]
        self.assertTrue(error)
        self.assertIn("output folder", error)

    def test_file_traversal_is_403(self):
        root = server.output_root()
        status, _, _ = request(
            self.url("/api/file?path=" + str(root / ".." / ".." / "SPEC.md"))
        , token=self.token)
        self.assertEqual(status, 403)

    def test_file_wrong_suffix_is_403(self):
        root = server.output_root()
        status, _, _ = request(self.url("/api/file?path=" + str(root / "episode.json")), token=self.token)
        self.assertEqual(status, 403)

    def test_file_missing_path_is_403(self):
        status, _, _ = request(self.url("/api/file"), token=self.token)
        self.assertEqual(status, 403)

    def test_reveal_outside_output_root_is_403(self):
        status, _, text = request(
            self.url("/api/reveal"), method="POST", body={"path": "/etc"}
        , token=self.token)
        self.assertEqual(status, 403)
        self.assertIn("output folder", json.loads(text)["error"])

    def test_reveal_home_is_403(self):
        from pathlib import Path

        status, _, _ = request(
            self.url("/api/reveal"), method="POST", body={"path": str(Path.home())}
        , token=self.token)
        self.assertEqual(status, 403)

    def test_safe_output_path_accepts_inside(self):
        root = server.output_root()
        resolved = server.safe_output_path(str(root / "x" / "transcript.md"))
        self.assertTrue(str(resolved).startswith(str(root)))

    def test_safe_output_path_rejects_outside(self):
        with self.assertRaises(PermissionError):
            server.safe_output_path("/etc/passwd")


class TestJobValidation(ServerTestCase):
    def test_empty_input_is_400(self):
        status, _, text = request(self.url("/api/jobs"), method="POST", body={"input": ""}, token=self.token)
        self.assertEqual(status, 400)
        error = json.loads(text)["error"]
        self.assertIn("Paste an Apple Podcasts link", error)
        self.assertIn("trackId", error)

    def test_garbage_input_is_400(self):
        status, _, text = request(
            self.url("/api/jobs"), method="POST", body={"input": "not a link"}
        , token=self.token)
        self.assertEqual(status, 400)
        self.assertIn("Could not read that input", json.loads(text)["error"])

    def test_missing_body_is_400(self):
        status, _, _ = request(self.url("/api/jobs"), method="POST", token=self.token)
        self.assertEqual(status, 400)

    def test_bad_actions_type_is_400(self):
        status, _, _ = request(
            self.url("/api/jobs"),
            method="POST",
            body={"input": "1000760424370", "actions": "export"},
        token=self.token,
        )
        self.assertEqual(status, 400)


def _fake_runner(job):
    """A fake runner: a few log lines and one fake output, touching no real data."""
    job.append_log("starting the fake job")
    job.append_log("second line\nthird line")  # multi-line input is split
    root = server.output_root()
    job.add_output("transcript", root / "fake-episode" / "transcript.md")
    job.append_log("All done.")


class TestJobLifecycle(ServerTestCase):
    runner = staticmethod(_fake_runner)

    def _wait_for(self, job_id, status, timeout=5.0):
        deadline = time.time() + timeout
        seen = []
        while time.time() < deadline:
            _, _, text = request(self.url(f"/api/jobs/{job_id}"), token=self.token)
            job = json.loads(text)
            seen.append(job["status"])
            if job["status"] == status:
                return job, seen
            time.sleep(0.02)
        self.fail(f"the job did not reach {status} within {timeout}s; saw: {seen}")

    def test_queued_running_done_and_log(self):
        status, _, text = request(
            self.url("/api/jobs"),
            method="POST",
            body={"input": "1000760424370", "actions": ["export"]},
        token=self.token,
        )
        self.assertEqual(status, 201)
        job_id = json.loads(text)["id"]
        self.assertTrue(job_id)

        job, _ = self._wait_for(job_id, "done")
        self.assertEqual(job["status"], "done")
        self.assertIsNone(job["error"])
        # The log is readable through /api/jobs/<id>, split into one entry per line
        self.assertIn("starting the fake job", job["log"])
        self.assertIn("second line", job["log"])
        self.assertIn("third line", job["log"])
        self.assertIn("All done.", job["log"])
        # The outputs are recorded
        self.assertEqual(len(job["outputs"]), 1)
        self.assertEqual(job["outputs"][0]["kind"], "transcript")
        self.assertEqual(job["outputs"][0]["name"], "transcript.md")
        self.assertIsNotNone(job["started_at"])
        self.assertIsNotNone(job["finished_at"])

    def test_export_always_added(self):
        from unittest import mock

        from podx import llm

        # This is about the action list, not about the machine. Creating a job that
        # summarises calls llm.ensure_ready(), which passes or fails depending on
        # whatever provider the developer happens to have configured - and on CI,
        # where nothing is configured, it would turn this into a 400.
        with mock.patch.object(llm, "ensure_ready"):
            status, _, text = request(
                self.url("/api/jobs"),
                method="POST",
                body={"input": "1000760424370", "actions": ["summarize"]},
                token=self.token,
            )
        self.assertEqual(status, 201)
        job_id = json.loads(text)["id"]
        job, _ = self._wait_for(job_id, "done")
        self.assertIn("export", job["actions"])
        self.assertIn("summarize", job["actions"])

    def test_job_appears_in_list(self):
        _, _, text = request(
            self.url("/api/jobs"), method="POST", body={"input": "1000760424370"}
        , token=self.token)
        job_id = json.loads(text)["id"]
        self._wait_for(job_id, "done")
        _, _, listing = request(self.url("/api/jobs"), token=self.token)
        ids = [j["id"] for j in json.loads(listing)]
        self.assertIn(job_id, ids)
        # The list view is a summary and carries no full log
        self.assertNotIn("log", json.loads(listing)[0])


def _failing_runner(job):
    from podx import PodxError

    job.append_log("starting")
    raise PodxError("That episode is not in your Apple Podcasts library.")


class TestJobError(ServerTestCase):
    runner = staticmethod(_failing_runner)

    def test_error_status_and_message(self):
        _, _, text = request(
            self.url("/api/jobs"), method="POST", body={"input": "1000760424370"}
        , token=self.token)
        job_id = json.loads(text)["id"]
        deadline = time.time() + 5
        job = None
        while time.time() < deadline:
            _, _, body = request(self.url(f"/api/jobs/{job_id}"), token=self.token)
            job = json.loads(body)
            if job["status"] in ("done", "error"):
                break
            time.sleep(0.02)
        self.assertEqual(job["status"], "error")
        self.assertIn("library", job["error"])
        self.assertTrue(any("Error:" in line for line in job["log"]))


class TestSerialExecution(unittest.TestCase):
    """Jobs must run serially: one at a time."""

    def test_serial(self):
        active = []
        peak = []
        lock = threading.Lock()

        def runner(job):
            with lock:
                active.append(job.id)
                peak.append(len(active))
            time.sleep(0.03)
            with lock:
                active.remove(job.id)

        q = jobs_mod.JobQueue(runner=runner)
        try:
            ids = [q.submit(input=str(i), actions=["export"]).id for i in range(5)]
            deadline = time.time() + 5
            while time.time() < deadline:
                if all(q.get(i).status in ("done", "error") for i in ids):
                    break
                time.sleep(0.01)
            self.assertTrue(all(q.get(i).status == "done" for i in ids))
            self.assertEqual(max(peak), 1, "jobs were not run serially")
        finally:
            q.stop()


class TestMarkdownRendering(unittest.TestCase):
    def test_headings_bold_list_paragraph(self):
        html = server.markdown_to_html(
            "# Heading\n\n- **Bold** one\n- item two\n\nA paragraph\ncontinued here\n"
        )
        self.assertIn("<h1>Heading</h1>", html)
        self.assertIn("<ul>", html)
        self.assertIn("<strong>Bold</strong>", html)
        self.assertIn("<p>A paragraph continued here</p>", html)

    def test_escapes_html(self):
        html = server.markdown_to_html("text <script>alert(1)</script>")
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_transcript_prefix_becomes_bold(self):
        html = server.markdown_to_html("**[00:00:00] SPEAKER_1:** Hey there.")
        self.assertIn("<strong>[00:00:00] SPEAKER_1:</strong> Hey there.", html)


class TestPortProbe(unittest.TestCase):
    def test_free_port_not_in_use(self):
        import socket

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.assertFalse(server.port_in_use(port))

    def test_bound_port_in_use(self):
        httpd, q = server.build_server(port=0, runner=lambda job: None)
        try:
            port = httpd.server_address[1]
            t = threading.Thread(
                target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
            )
            t.start()
            self.assertTrue(server.port_in_use(port))
            httpd.shutdown()
            t.join(timeout=5)
        finally:
            httpd.server_close()
            q.stop()


def _waiting_runner(job):
    """Pretend to enter the waiting state and report the remaining seconds once."""
    job.append_log("Opening in the Podcasts app: podcasts://example")
    job.set_waiting(120)
    job.append_log("Waiting for the transcript... 120 seconds left")


class TestWaitingCountdown(ServerTestCase):
    runner = staticmethod(_waiting_runner)

    def test_waiting_seconds_left_exposed_then_cleared(self):
        _, _, text = request(
            self.url("/api/jobs"), method="POST", body={"input": "1000760424370"}
        , token=self.token)
        job_id = json.loads(text)["id"]
        deadline = time.time() + 5
        job = None
        while time.time() < deadline:
            _, _, body = request(self.url(f"/api/jobs/{job_id}"), token=self.token)
            job = json.loads(body)
            if job["status"] == "done":
                break
            time.sleep(0.02)
        self.assertEqual(job["status"], "done")
        # The waiting state must clear when the job ends, or the banner sticks
        self.assertIsNone(job["waiting_seconds_left"])
        self.assertTrue(any("120 seconds left" in line for line in job["log"]))

    def test_field_present_in_summary_and_detail(self):
        _, _, text = request(
            self.url("/api/jobs"), method="POST", body={"input": "1000760424370"}
        , token=self.token)
        job_id = json.loads(text)["id"]
        _, _, body = request(self.url(f"/api/jobs/{job_id}"), token=self.token)
        self.assertIn("waiting_seconds_left", json.loads(body))
        _, _, listing = request(self.url("/api/jobs"), token=self.token)
        self.assertIn("waiting_seconds_left", json.loads(listing)[0])


class TestJobWaitingState(unittest.TestCase):
    def test_set_waiting_roundtrip(self):
        job = jobs_mod.Job(id="x", input="1", actions=["export"])
        self.assertIsNone(job.waiting_seconds_left)
        job.set_waiting(90)
        self.assertEqual(job.summary_dict()["waiting_seconds_left"], 90)
        job.set_waiting(0)
        self.assertEqual(job.summary_dict()["waiting_seconds_left"], 0)
        job.set_waiting(-5)  # negatives clamp to 0
        self.assertEqual(job.summary_dict()["waiting_seconds_left"], 0)
        job.set_waiting(None)
        self.assertIsNone(job.summary_dict()["waiting_seconds_left"])


class TestWatchOnTick(unittest.TestCase):
    """The on_tick callback of watch.wait_for_ttml. No real cache, no app opened."""

    def test_ticks_then_clears_on_timeout(self):
        from unittest import mock

        from podx import PodxError
        from podx import watch as watch_mod
        from podx.library import Episode

        ep = Episode(track_id=1, title="t", clean_url="https://x/id1")
        ep.find_ttml = lambda: None  # type: ignore[method-assign]
        ticks = []
        clock_values = iter([0.0, 0.0, 5.0, 20.0, 61.0, 61.0])
        with mock.patch.object(watch_mod, "glob_ttml", return_value=None):
            with self.assertRaises(PodxError):
                watch_mod.wait_for_ttml(
                    ep,
                    seconds=60,
                    poll=1,
                    opener=lambda url: True,
                    sleeper=lambda _s: None,
                    clock=lambda: next(clock_values),
                    log=lambda _m: None,
                    on_tick=ticks.append,
                )
        self.assertEqual(ticks[0], 60)          # the total is reported on entering the wait
        self.assertIsNone(ticks[-1])            # cleared at the end
        self.assertTrue(any(isinstance(t, int) and t < 60 for t in ticks))

    def test_clears_when_found(self):
        from unittest import mock
        from pathlib import Path

        from podx import watch as watch_mod
        from podx.library import Episode

        target = Path("/tmp/whatever.ttml")
        ep = Episode(track_id=1, title="t", clean_url="https://x/id1")
        ep.find_ttml = lambda: target  # type: ignore[method-assign]
        ticks = []
        with mock.patch.object(watch_mod, "glob_ttml", return_value=None):
            got = watch_mod.wait_for_ttml(
                ep,
                seconds=60,
                opener=lambda url: True,
                sleeper=lambda _s: None,
                clock=lambda: 0.0,
                log=lambda _m: None,
                on_tick=ticks.append,
            )
        self.assertEqual(got, target)
        self.assertIsNone(ticks[-1])


class TestSettingsEndpoints(ServerTestCase):
    """The settings API. HOME points at a temp dir, so the real config is untouched."""

    def setUp(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock

        from podx import config

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        home = Path(self._tmp.name)
        patcher = mock.patch.object(Path, "home", staticmethod(lambda: home))
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for names in config.ENV_KEYS.values():
            for var in names:
                os.environ.pop(var, None)

    def get(self):
        status, _, text = request(self.url("/api/settings"), token=self.token)
        self.assertEqual(status, 200)
        return json.loads(text)

    def post(self, body):
        status, _, text = request(self.url("/api/settings"), method="POST", body=body, token=self.token)
        return status, json.loads(text)

    def provider(self, data, name):
        return next(p for p in data["providers"] if p["id"] == name)

    # -- reading -----------------------------------------------------------

    def test_get_defaults(self):
        data = self.get()
        self.assertEqual(data["provider"], "claude-cli")
        self.assertIn("config_path", data)
        self.assertIn("output_root", data)

    def test_all_four_portals_are_offered(self):
        data = self.get()
        ids = [p["id"] for p in data["providers"]]
        self.assertEqual(ids, ["claude-cli", "anthropic", "gemini", "openai"])

    def test_keyed_providers_are_marked_and_carry_a_signup_link(self):
        data = self.get()
        self.assertFalse(self.provider(data, "claude-cli")["needs_key"])
        for name in ("anthropic", "gemini", "openai"):
            entry = self.provider(data, name)
            self.assertTrue(entry["needs_key"])
            self.assertFalse(entry["has_key"])
            self.assertTrue(entry["key_url"].startswith("https://"))
            self.assertTrue(entry["env_vars"])

    def test_claude_cli_portal_reports_the_binary(self):
        entry = self.provider(self.get(), "claude-cli")
        self.assertIn("cli_path", entry)
        self.assertIn("ready", entry)

    # -- writing -----------------------------------------------------------

    def test_switch_provider(self):
        for name in ("gemini", "openai", "anthropic", "claude-cli"):
            with self.subTest(provider=name):
                status, data = self.post({"provider": name})
                self.assertEqual(status, 200)
                self.assertEqual(data["provider"], name)

    def test_invalid_provider_is_400(self):
        status, data = self.post({"provider": "hal9000"})
        self.assertEqual(status, 400)
        self.assertIn("claude-cli", data["error"])

    def test_keys_are_saved_per_provider(self):
        _, data = self.post(
            {"keys": {"gemini": "gemini-secret-value", "openai": "openai-secret-value"}}
        )
        self.assertTrue(self.provider(data, "gemini")["has_key"])
        self.assertTrue(self.provider(data, "openai")["has_key"])
        self.assertFalse(self.provider(data, "anthropic")["has_key"])

    def test_never_echoes_a_key(self):
        secret = "sk-ant-supersecretvalue1234567890"
        self.post({"provider": "anthropic", "keys": {"anthropic": secret}})
        _, _, text = request(self.url("/api/settings"), token=self.token)
        self.assertNotIn(secret, text, "the API must never echo a full key back")
        entry = self.provider(json.loads(text), "anthropic")
        self.assertTrue(entry["has_key"])
        self.assertEqual(entry["key_source"], "config")
        self.assertIn("…", entry["key_masked"])

    def test_empty_key_keeps_the_existing_one(self):
        self.post({"keys": {"anthropic": "sk-ant-keepme12345678"}})
        self.post({"keys": {"anthropic": ""}})
        self.assertTrue(self.provider(self.get(), "anthropic")["has_key"])

    def test_clear_removes_one_key_only(self):
        self.post({"keys": {"anthropic": "sk-ant-deleteme12345", "gemini": "keep-me-here"}})
        _, data = self.post({"clear": ["anthropic"]})
        self.assertFalse(self.provider(data, "anthropic")["has_key"])
        self.assertTrue(self.provider(data, "gemini")["has_key"])

    def test_model_override_roundtrip(self):
        _, data = self.post({"models": {"openai": "gpt-4o"}})
        self.assertEqual(self.provider(data, "openai")["model"], "gpt-4o")
        _, data = self.post({"models": {"openai": ""}})
        self.assertEqual(self.provider(data, "openai")["model"], "")

    def test_output_root_roundtrip(self):
        _, data = self.post({"output_root": "~/Podcasts"})
        self.assertTrue(data["output_root"].endswith("Podcasts"))

    def test_config_file_mode_after_http_save(self):
        import stat as stat_mod

        from podx import config

        self.post({"keys": {"anthropic": "sk-ant-modecheck123"}})
        mode = stat_mod.S_IMODE(config.config_path().stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_a_key_is_never_written_for_the_cli_provider(self):
        _, data = self.post({"provider": "claude-cli", "keys": {"claude-cli": "nope"}})
        self.assertFalse(self.provider(data, "claude-cli")["has_key"])

    # -- the test endpoint -------------------------------------------------

    def test_test_endpoint_reports_failure_without_raising(self):
        from unittest import mock

        from podx import PodxError, llm

        with mock.patch.object(
            llm, "test_connection", side_effect=PodxError("The API rejected your key.", 3)
        ):
            status, _, text = request(self.url("/api/settings/test"), method="POST", token=self.token)
        self.assertEqual(status, 200)
        data = json.loads(text)
        self.assertFalse(data["ok"])
        self.assertIn("rejected your key", data["error"])

    def test_test_endpoint_success(self):
        from unittest import mock

        from podx import llm

        with mock.patch.object(llm, "test_connection", return_value="OK"):
            _, _, text = request(self.url("/api/settings/test"), method="POST", token=self.token)
        data = json.loads(text)
        self.assertTrue(data["ok"])
        self.assertEqual(data["reply"], "OK")
        self.assertEqual(data["provider"], "claude-cli")

    def test_test_endpoint_names_the_active_provider(self):
        from unittest import mock

        from podx import llm

        self.post({"provider": "gemini", "keys": {"gemini": "k"}})
        with mock.patch.object(llm, "test_connection", return_value="OK"):
            _, _, text = request(self.url("/api/settings/test"), method="POST", token=self.token)
        self.assertEqual(json.loads(text)["provider"], "gemini")


# ---------------------------------------------------------------------------
# Access control: loopback is not a boundary on its own, so every request has to
# pass a Host check, an Origin check, and the session token.
# ---------------------------------------------------------------------------

class TestAccessControl(ServerTestCase):
    """What stops another local program, or a web page, from driving podx."""

    # -- the session token -------------------------------------------------

    def test_api_without_a_token_is_401(self):
        status, _, text = request(self.url("/api/jobs"))
        self.assertEqual(status, 401)
        self.assertIn("session token", json.loads(text)["error"])

    def test_api_with_a_wrong_token_is_401(self):
        status, _, _ = request(self.url("/api/jobs"), token="not-the-token")
        self.assertEqual(status, 401)

    def test_a_token_of_the_right_length_still_fails(self):
        """Guards against any comparison that only checks the shape of the value."""
        forged = "x" * len(self.token)
        status, _, _ = request(self.url("/api/jobs"), token=forged)
        self.assertEqual(status, 401)

    def test_token_in_the_query_string_is_accepted(self):
        # EventSource and window.open cannot set a header, so this path must work.
        status, _, _ = request(self.url(f"/api/jobs?t={self.token}"))
        self.assertEqual(status, 200)

    def test_token_in_the_cookie_is_accepted(self):
        status, _, _ = request(
            self.url("/api/jobs"), headers={"Cookie": f"podx_token={self.token}"}
        )
        self.assertEqual(status, 200)

    def test_every_mutating_endpoint_is_guarded(self):
        for path in ("/api/jobs", "/api/reveal", "/api/settings", "/api/quit"):
            with self.subTest(path=path):
                status, _, _ = request(self.url(path), method="POST", body={})
                self.assertEqual(status, 401, f"{path} accepted an untokened POST")

    def test_every_reading_endpoint_is_guarded(self):
        for path in ("/api/jobs", "/api/settings", "/api/library", "/api/file?path=x"):
            with self.subTest(path=path):
                status, _, _ = request(self.url(path))
                self.assertEqual(status, 401, f"{path} answered without a token")

    # -- the page ----------------------------------------------------------

    def test_index_without_a_token_explains_how_to_relaunch(self):
        status, _, text = request(self.url("/"))
        self.assertEqual(status, 401)
        self.assertIn("podx serve", text)

    def test_index_with_a_token_serves_the_app_and_sets_a_cookie(self):
        status, headers, text = request(self.url(f"/?t={self.token}"))
        self.assertEqual(status, 200)
        self.assertIn("Paste an Apple Podcasts episode link", text)
        cookie = headers.get("Set-Cookie", "")
        self.assertIn(f"podx_token={self.token}", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("HttpOnly", cookie)

    def test_favicon_needs_no_token(self):
        status, _, _ = request(self.url("/favicon.ico"))
        self.assertEqual(status, 204)

    # -- Host: the DNS rebinding defence -----------------------------------

    def test_a_foreign_host_header_is_403(self):
        """DNS rebinding resolves an attacker's name to 127.0.0.1; Host gives it away."""
        status, _, text = request(
            self.url("/api/jobs"),
            token=self.token,
            headers={"Host": f"evil.example.com:{self.port}"},
        )
        self.assertEqual(status, 403)
        self.assertIn("127.0.0.1", json.loads(text)["error"])

    def test_a_host_naming_another_port_is_403(self):
        status, _, _ = request(
            self.url("/api/jobs"),
            token=self.token,
            headers={"Host": "127.0.0.1:1"},
        )
        self.assertEqual(status, 403)

    def test_localhost_is_accepted(self):
        status, _, _ = request(
            self.url("/api/jobs"),
            token=self.token,
            headers={"Host": f"localhost:{self.port}"},
        )
        self.assertEqual(status, 200)

    def test_the_host_check_runs_before_the_token_check(self):
        status, _, _ = request(
            self.url("/api/jobs"), headers={"Host": "evil.example.com"}
        )
        self.assertEqual(status, 403)

    # -- Origin: the cross-site defence ------------------------------------

    def test_a_foreign_origin_is_403(self):
        status, _, text = request(
            self.url("/api/quit"),
            method="POST",
            body={},
            token=self.token,
            headers={"Origin": "https://evil.example.com"},
        )
        self.assertEqual(status, 403)
        self.assertIn("Cross-origin", json.loads(text)["error"])

    def test_our_own_origin_is_accepted(self):
        status, _, _ = request(
            self.url("/api/jobs"),
            token=self.token,
            headers={"Origin": f"http://127.0.0.1:{self.port}"},
        )
        self.assertEqual(status, 200)

    def test_a_missing_origin_is_fine(self):
        """Same-origin GETs and non-browser clients send no Origin at all."""
        status, _, _ = request(self.url("/api/jobs"), token=self.token)
        self.assertEqual(status, 200)

    def test_quit_survives_a_drive_by_post(self):
        """The whole point: a web page must not be able to shut podx down."""
        status, _, _ = request(
            self.url("/api/quit"),
            method="POST",
            body={},
            headers={"Origin": "https://evil.example.com"},
        )
        self.assertEqual(status, 403)
        # Still alive.
        status, _, _ = request(self.url("/api/jobs"), token=self.token)
        self.assertEqual(status, 200)


class TestSessionFile(unittest.TestCase):
    """The session file lets a second `podx serve` find the running instance."""

    def setUp(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        home = Path(self._tmp.name)
        patcher = mock.patch.object(Path, "home", staticmethod(lambda: home))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_roundtrip(self):
        from podx import session

        token = session.new_token()
        session.write(47321, token)
        self.assertEqual(session.token_for_port(47321), token)

    def test_token_is_long_and_unpredictable(self):
        from podx import session

        tokens = {session.new_token() for _ in range(50)}
        self.assertEqual(len(tokens), 50)
        self.assertGreaterEqual(min(len(t) for t in tokens), 32)

    def test_file_mode_is_0600(self):
        import stat as stat_mod

        from podx import session

        path = session.write(47321, session.new_token())
        self.assertEqual(stat_mod.S_IMODE(path.stat().st_mode), 0o600)

    def test_a_different_port_gets_no_token(self):
        from podx import session

        session.write(47321, session.new_token())
        self.assertIsNone(session.token_for_port(47322))

    def test_missing_file_reads_as_none(self):
        from podx import session

        self.assertIsNone(session.read())
        self.assertIsNone(session.token_for_port(47321))

    def test_corrupt_file_reads_as_none(self):
        from podx import session

        session.session_path().parent.mkdir(parents=True, exist_ok=True)
        session.session_path().write_text("{not json", encoding="utf-8")
        self.assertIsNone(session.read())

    def test_clear_only_removes_our_own_instance(self):
        from podx import session

        session.write(47321, session.new_token())
        session.clear(47322)
        self.assertIsNotNone(session.read())
        session.clear(47321)
        self.assertIsNone(session.read())

    def test_page_url_carries_the_token(self):
        from podx import server

        url = server.page_url(47321, "abc123")
        self.assertIn("t=abc123", url)
        self.assertTrue(url.startswith("http://127.0.0.1:47321/"))


if __name__ == "__main__":
    unittest.main()
