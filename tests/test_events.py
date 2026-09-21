"""The JSON event stream and the shared pipeline that the Podx app drives."""

import io
import json
import unittest
from datetime import datetime
from unittest import mock

import _bootstrap  # noqa: F401

from podx import EXIT_LLM, PodxError
from podx import actions, events
from podx.library import Episode


def read(stream) -> list:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


class TestEmitter(unittest.TestCase):
    def setUp(self):
        self.stream = io.StringIO()
        self.out = events.Emitter(self.stream)

    def test_each_event_is_one_json_line(self):
        self.out.log("first")
        self.out.log("second")
        self.out.done()
        lines = self.stream.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            json.loads(line)  # every line stands alone

    def test_a_multiline_message_becomes_several_events(self):
        """A reader parses one JSON object per line, so a raw newline would break it."""
        self.out.log("one\ntwo\nthree")
        self.assertEqual([e["message"] for e in read(self.stream)], ["one", "two", "three"])

    def test_non_ascii_survives(self):
        self.out.log("要点 · résumé")
        self.assertEqual(read(self.stream)[0]["message"], "要点 · résumé")

    def test_episode_event_carries_what_the_ui_shows(self):
        episode = Episode(
            track_id=42,
            title="An Episode",
            show_title="A Show",
            author="Someone",
            pub_date=datetime(2026, 9, 2),
            collection_id=7,
            clean_url="https://podcasts.apple.com/us/podcast/x/id7",
        )
        self.out.episode(episode)
        event = read(self.stream)[0]
        self.assertEqual(event["event"], "episode")
        self.assertEqual(event["track_id"], 42)
        self.assertEqual(event["title"], "An Episode")
        self.assertEqual(event["show"], "A Show")
        self.assertEqual(event["published"], "2026-09-02")
        self.assertIn("i=42", event["link"])

    def test_output_event_splits_the_path_and_name(self):
        self.out.output("summary", "/tmp/somewhere/summary.en.md")
        event = read(self.stream)[0]
        self.assertEqual(event["kind"], "summary")
        self.assertEqual(event["name"], "summary.en.md")
        self.assertEqual(event["path"], "/tmp/somewhere/summary.en.md")

    def test_waiting_clamps_and_passes_none_through(self):
        self.out.waiting(30)
        self.out.waiting(-5)
        self.out.waiting(None)
        self.assertEqual([e["seconds_left"] for e in read(self.stream)], [30, 0, None])

    def test_error_carries_the_exit_code(self):
        self.out.error("it broke", 3)
        event = read(self.stream)[0]
        self.assertEqual(event["event"], "error")
        self.assertEqual(event["code"], 3)

    def test_disabled_emitter_writes_nothing(self):
        quiet = events.Emitter(self.stream, enabled=False)
        quiet.log("x")
        quiet.done()
        self.assertEqual(self.stream.getvalue(), "")


class TestPipeline(unittest.TestCase):
    """run_pipeline is the one sequence behind both the app and the web interface."""

    def setUp(self):
        self.episode = Episode(track_id=7, title="Ep", show_title="Show")
        self.calls = []
        self.logs = []
        self.outputs = []

        patches = {
            "resolve": mock.patch.object(
                actions, "resolve", return_value=self.episode),
            "ready": mock.patch.object(actions.llm, "ensure_ready"),
            "outdir": mock.patch.object(
                actions, "output_dir_for", side_effect=self._out_dir),
        }
        self.mocks = {name: p.start() for name, p in patches.items()}
        for p in patches.values():
            self.addCleanup(p.stop)

        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def _out_dir(self, episode, out=None):
        from pathlib import Path
        return Path(self._tmp.name)

    def _fake(self, kind):
        def run(*args, **kwargs):
            self.calls.append(kind)
            from pathlib import Path
            result = mock.Mock()
            result.path = Path(self._tmp.name) / f"{kind}.md"
            return result
        return run

    def run_pipeline(self, **kwargs):
        with mock.patch.object(actions, "run_export", self._fake("transcript")), \
             mock.patch.object(actions, "run_summarize", self._fake("summary")), \
             mock.patch.object(actions, "run_translate", self._fake("translation")):
            actions.run_pipeline(
                "7",
                log=self.logs.append,
                on_output=lambda kind, path: self.outputs.append(kind),
                **kwargs,
            )

    def test_export_only_by_default(self):
        self.run_pipeline()
        self.assertEqual(self.calls, ["transcript"])
        self.assertEqual(self.outputs, ["transcript"])

    def test_order_is_export_then_summarize_then_translate(self):
        self.run_pipeline(summarize=True, translate=True)
        self.assertEqual(self.calls, ["transcript", "summary", "translation"])

    def test_the_episode_is_reported_before_any_work(self):
        seen = []
        with mock.patch.object(actions, "run_export", self._fake("transcript")):
            actions.run_pipeline(
                "7", log=self.logs.append,
                on_episode=lambda ep: seen.append(("episode", len(self.calls))))
        self.assertEqual(seen, [("episode", 0)], "the title must appear before the work")

    def test_the_provider_is_checked_before_exporting(self):
        """Fail fast: never export, or wait for a transcript, only to fail at the end."""
        order = []
        self.mocks["ready"].side_effect = lambda: order.append("ready")

        def export(*a, **k):
            order.append("export")
            result = mock.Mock()
            from pathlib import Path
            result.path = Path(self._tmp.name) / "t.md"
            return result

        with mock.patch.object(actions, "run_export", export), \
             mock.patch.object(actions, "run_summarize", self._fake("summary")):
            actions.run_pipeline("7", summarize=True, log=self.logs.append)
        self.assertEqual(order[:2], ["ready", "export"])

    def test_no_provider_check_when_only_exporting(self):
        """Exporting has never needed an AI provider and must not start needing one."""
        self.run_pipeline()
        self.mocks["ready"].assert_not_called()

    def test_a_provider_failure_stops_before_exporting(self):
        self.mocks["ready"].side_effect = PodxError("no provider", EXIT_LLM)
        with self.assertRaises(PodxError):
            self.run_pipeline(summarize=True)
        self.assertEqual(self.calls, [], "nothing should have run")


if __name__ == "__main__":
    unittest.main()
