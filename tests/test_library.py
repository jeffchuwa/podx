"""Pure helpers only: link parsing, timestamp conversion, filename cleanup.

Nothing here touches the real Podcasts database.
"""

import unittest
from datetime import datetime, timezone

import _bootstrap  # noqa: F401

import podx.library as lib
import podx.watch as watch
from podx import PodxError
from unittest import mock

from podx.library import (
    COREDATA_EPOCH_OFFSET,
    Episode,
    coredata_to_datetime,
    episode_url,
    format_duration,
    east_asian_width,
    pad_display,
    parse_collection_id,
    parse_track_id,
    cached_track_ids,
    sanitize_filename,
    to_podcasts_scheme,
    track_id_from_ttml_name,
)


class TestParseTrackId(unittest.TestCase):
    def test_full_url(self):
        self.assertEqual(
            parse_track_id(
                "https://podcasts.apple.com/us/podcast/odd-lots/id1056200096?i=1000760424370"
            ),
            1000760424370,
        )

    def test_podcasts_scheme(self):
        self.assertEqual(
            parse_track_id("podcasts://podcasts.apple.com/podcast/id1056200096?i=1000760424370"),
            1000760424370,
        )

    def test_no_slug(self):
        self.assertEqual(
            parse_track_id("https://podcasts.apple.com/us/podcast/id1056200096?i=123456"),
            123456,
        )

    def test_i_after_other_params(self):
        self.assertEqual(
            parse_track_id("https://podcasts.apple.com/us/podcast/x/id1?l=en&at=1001l&i=999"),
            999,
        )

    def test_i_before_other_params(self):
        self.assertEqual(parse_track_id("https://podcasts.apple.com/x/id1?i=999&l=en"), 999)

    def test_plain_digits(self):
        self.assertEqual(parse_track_id("1000760424370"), 1000760424370)
        self.assertEqual(parse_track_id("  1000760424370  "), 1000760424370)

    def test_none_cases(self):
        for bad in (None, "", "   ", "not-a-link", "https://example.com/foo"):
            self.assertIsNone(parse_track_id(bad), bad)

    def test_url_without_i(self):
        self.assertIsNone(
            parse_track_id("https://podcasts.apple.com/us/podcast/odd-lots/id1056200096")
        )


class TestParseCollectionId(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(
            parse_collection_id(
                "https://podcasts.apple.com/us/podcast/odd-lots/id1056200096?i=1000760424370"
            ),
            1056200096,
        )

    def test_missing(self):
        self.assertIsNone(parse_collection_id("https://podcasts.apple.com/us/podcast/odd-lots"))
        self.assertIsNone(parse_collection_id(""))


class TestCoreDataTimestamp(unittest.TestCase):
    def test_offset_constant(self):
        self.assertEqual(COREDATA_EPOCH_OFFSET, 978307200)

    def test_zero_is_2001(self):
        dt = coredata_to_datetime(0).astimezone(timezone.utc)
        self.assertEqual(dt, datetime(2001, 1, 1, tzinfo=timezone.utc))

    def test_known_value(self):
        # 797414400 is 2026-04-09, the ZPUBDATE of a real Odd Lots episode
        dt = coredata_to_datetime(797414400).astimezone(timezone.utc)
        self.assertEqual(dt.year, 2026)
        self.assertEqual(dt.month, 4)
        self.assertEqual(dt.day, 9)

    def test_none_and_garbage(self):
        self.assertIsNone(coredata_to_datetime(None))
        self.assertIsNone(coredata_to_datetime("abc"))


class TestFormatDuration(unittest.TestCase):
    def test_values(self):
        self.assertEqual(format_duration(3055.793), "50:56")
        self.assertEqual(format_duration(59), "00:59")
        self.assertEqual(format_duration(3600), "1:00:00")
        self.assertEqual(format_duration(0), "00:00")
        self.assertEqual(format_duration(None), "")
        self.assertEqual(format_duration("nope"), "")


class TestSanitizeFilename(unittest.TestCase):
    def test_illegal_chars_removed(self):
        out = sanitize_filename('a/b:c?d*e"f<g>h|i')
        for ch in '/:?*"<>|':
            self.assertNotIn(ch, out)

    def test_whitespace_collapsed(self):
        self.assertEqual(sanitize_filename("a   b\tc"), "a b c")

    def test_truncation(self):
        long = "x" * 200
        self.assertEqual(len(sanitize_filename(long)), 80)
        self.assertEqual(len(sanitize_filename(long, max_length=10)), 10)

    def test_empty(self):
        self.assertEqual(sanitize_filename(""), "untitled")
        self.assertEqual(sanitize_filename("   "), "untitled")
        self.assertEqual(sanitize_filename("///"), "untitled")

    def test_real_title(self):
        self.assertEqual(
            sanitize_filename("Thomas Peterffy on Interactive Brokers' Plan"),
            "Thomas Peterffy on Interactive Brokers' Plan",
        )


class TestEpisodeUrl(unittest.TestCase):
    def test_clean_url_plus_track(self):
        self.assertEqual(
            episode_url("https://podcasts.apple.com/us/podcast/odd-lots/id1056200096", 1056200096, 42),
            "https://podcasts.apple.com/us/podcast/odd-lots/id1056200096?i=42",
        )

    def test_existing_query(self):
        self.assertEqual(episode_url("https://x/y?l=en", 1, 42), "https://x/y?l=en&i=42")

    def test_fallback_to_collection(self):
        self.assertEqual(
            episode_url(None, 1056200096, 42),
            "https://podcasts.apple.com/us/podcast/id1056200096?i=42",
        )

    def test_nothing(self):
        self.assertEqual(episode_url(None, None, 42), "")


class TestPodcastsScheme(unittest.TestCase):
    """`open https://...` goes to the browser; only podcasts:// raises the app."""

    def test_https_rewritten(self):
        self.assertEqual(
            to_podcasts_scheme(
                "https://podcasts.apple.com/us/podcast/odd-lots/id1056200096?i=1000787605034"
            ),
            "podcasts://podcasts.apple.com/us/podcast/odd-lots/id1056200096?i=1000787605034",
        )

    def test_http_rewritten(self):
        self.assertEqual(to_podcasts_scheme("http://podcasts.apple.com/x"), "podcasts://podcasts.apple.com/x")

    def test_already_podcasts_scheme(self):
        url = "podcasts://podcasts.apple.com/x?i=1"
        self.assertEqual(to_podcasts_scheme(url), url)

    def test_empty(self):
        self.assertEqual(to_podcasts_scheme(""), "")
        self.assertEqual(to_podcasts_scheme(None), "")

    def test_episode_app_url(self):
        ep = Episode(
            track_id=1000787605034,
            title="t",
            collection_id=1056200096,
            clean_url="https://podcasts.apple.com/us/podcast/odd-lots/id1056200096",
        )
        self.assertEqual(
            ep.app_url,
            "podcasts://podcasts.apple.com/us/podcast/odd-lots/id1056200096?i=1000787605034",
        )
        # The https:// form is still what goes in the document header's Link field
        self.assertTrue(ep.url.startswith("https://"))


class TestDisplayWidth(unittest.TestCase):
    def test_width(self):
        self.assertEqual(east_asian_width("abc"), 3)
        self.assertEqual(east_asian_width("\u65e5\u671f"), 4)  # two full-width chars
        self.assertEqual(east_asian_width("Odd Lots"), 8)
        self.assertEqual(east_asian_width(""), 0)

    def test_pad_aligns_by_display_width(self):
        self.assertEqual(east_asian_width(pad_display("\u65e5\u671f", 10)), 10)
        self.assertEqual(east_asian_width(pad_display("Show", 10)), 10)
        self.assertEqual(pad_display("ab", 5), "ab   ")

    def test_pad_truncates(self):
        out = pad_display("The Mishal Husain Show", 10)
        self.assertEqual(east_asian_width(out), 10)
        self.assertTrue(out.rstrip().endswith("…"))


class TestEpisodePaths(unittest.TestCase):
    def _episode(self):
        return Episode(
            track_id=1000760424370,
            title="Thomas Peterffy on Interactive Brokers' Plan",
            show_title="Odd Lots",
            transcript_identifiers=[
                "PodcastContent211/v4/bf/33/33/uuid-a/transcript_1000760424370.ttml",
                "PodcastContent221/v4/51/45/29/uuid-b/transcript_1000760424370.ttml",
                "PodcastContent211/v4/bf/33/33/uuid-a/transcript_1000760424370.ttml",
            ],
        )

    def test_candidates_dedup_and_order(self):
        paths = self._episode().candidate_ttml_paths()
        self.assertEqual(len(paths), 2)
        self.assertIn("PodcastContent211", str(paths[0]))
        self.assertIn("PodcastContent221", str(paths[1]))

    def test_candidate_suffix(self):
        first = self._episode().candidate_ttml_paths()[0]
        self.assertTrue(
            first.name.endswith("transcript_1000760424370.ttml-1000760424370.ttml"), first.name
        )

    def test_no_hardcoded_home(self):
        from pathlib import Path

        first = self._episode().candidate_ttml_paths()[0]
        self.assertTrue(str(first).startswith(str(Path.home())))

    def test_output_dirname(self):
        self.assertEqual(
            self._episode().output_dirname,
            "Odd Lots - Thomas Peterffy on Interactive Brokers' Plan",
        )

    def test_empty_identifiers(self):
        ep = Episode(track_id=1, title="t", transcript_identifiers=[None, None, None])
        self.assertEqual(ep.candidate_ttml_paths(), [])


class TestNoHardcodedPaths(unittest.TestCase):
    def test_source_has_no_home_directory(self):
        """No module may hardcode a home directory: this ships to other people's Macs."""
        for path in sorted((_bootstrap.SRC / "podx").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("/Users/", text, f"{path.name} hardcodes a home directory")

    def test_no_module_is_written_in_anything_but_english(self):
        """The project is English-only, so no CJK should appear in the source."""
        for path in sorted((_bootstrap.SRC / "podx").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            offenders = [c for c in text if "\u4e00" <= c <= "\u9fff"]
            self.assertEqual(offenders, [], f"{path.name} still contains CJK text")



# ---------------------------------------------------------------------------
# The watch flow, with fake opener / sleeper / clock. No real cache, no app opened.
# ---------------------------------------------------------------------------

class TestWatch(unittest.TestCase):
    def setUp(self):
        from unittest import mock

        from podx import watch as watch_mod

        self.opened = []
        # The real cache must be masked out, or a machine that happens to have this
        # trackId cached would make the result meaningless
        patcher = mock.patch.object(watch_mod, "glob_ttml", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.logged = []
        def run(*args, **kwargs):
            kwargs.setdefault("log", self.logged.append)
            return watch_mod.wait_for_ttml(*args, **kwargs)

        self.wait_for_ttml = run

    def _episode(self, found=None):
        ep = Episode(
            track_id=1000787605034,
            title="t",
            show_title="s",
            clean_url="https://podcasts.apple.com/us/podcast/odd-lots/id1056200096",
        )
        ep.find_ttml = lambda: found  # type: ignore[method-assign]
        return ep

    def _opener(self, url):
        self.opened.append(url)
        return True

    def test_wait_zero_exits_with_code_2_and_never_opens_app(self):
        from podx import EXIT_TIMEOUT, PodxError

        with self.assertRaises(PodxError) as ctx:
            self.wait_for_ttml(self._episode(), seconds=0, opener=self._opener)
        self.assertEqual(ctx.exception.code, EXIT_TIMEOUT)
        self.assertEqual(self.opened, [], "--wait 0 must not open the Podcasts app")

    def test_timeout_exits_with_code_2(self):
        from podx import EXIT_TIMEOUT, PodxError

        ticks = iter([0.0, 0.0, 3.0, 6.0, 9.0, 12.0])
        with self.assertRaises(PodxError) as ctx:
            self.wait_for_ttml(
                self._episode(),
                seconds=5,
                poll=1,
                opener=self._opener,
                sleeper=lambda _s: None,
                clock=lambda: next(ticks),
            )
        self.assertEqual(ctx.exception.code, EXIT_TIMEOUT)
        self.assertEqual(
            self.opened,
            [
                "podcasts://podcasts.apple.com/us/podcast/odd-lots/"
                "id1056200096?i=1000787605034"
            ],
            "podcasts:// is required to raise the app; open sends https:// to a browser",
        )
        # The guidance goes through the log callback, which the server needs for its banner
        self.assertTrue(any("Opening in the Podcasts app" in line for line in self.logged))
        self.assertTrue(any("Transcript" in line for line in self.logged))

    def test_countdown_logged_every_10s(self):
        from podx import PodxError

        ticks = iter([0.0, 0.0, 5.0, 11.0, 22.0, 40.0, 61.0, 61.0])
        with self.assertRaises(PodxError):
            self.wait_for_ttml(
                self._episode(),
                seconds=60,
                poll=1,
                opener=self._opener,
                sleeper=lambda _s: None,
                clock=lambda: next(ticks),
            )
        countdown = [line for line in self.logged if "seconds left" in line]
        self.assertTrue(countdown, "the remaining time should be logged periodically")
        self.assertIn(watch.WAITING_MARKER, countdown[0])

    def test_returns_path_when_found(self):
        from pathlib import Path

        target = Path("/tmp/does-not-need-to-exist.ttml")
        slept = []
        result = self.wait_for_ttml(
            self._episode(found=target),
            seconds=10,
            opener=self._opener,
            sleeper=slept.append,
            clock=lambda: 0.0,
        )
        self.assertEqual(result, target)
        self.assertEqual(slept, [1.0])  # settle for 1s after finding the file

class TestTtmlFilenameParsing(unittest.TestCase):
    """Parsing a trackId out of a cache filename: the basis of the fast cached scan."""

    def test_valid_name(self):
        self.assertEqual(
            track_id_from_ttml_name(
                "transcript_1000760424370.ttml-1000760424370.ttml"
            ),
            1000760424370,
        )

    def test_mismatched_ids_rejected(self):
        self.assertIsNone(
            track_id_from_ttml_name("transcript_111.ttml-222.ttml")
        )

    def test_rejects_other_names(self):
        for bad in (
            "",
            None,
            "transcript_.ttml-.ttml",
            "transcript_abc.ttml-abc.ttml",
            "1000760424370.ttml",
            "transcript_123.ttml",
            "prefix_transcript_123.ttml-123.ttml",
            "transcript_123.ttml-123.ttml.bak",
        ):
            self.assertIsNone(track_id_from_ttml_name(bad), bad)

    def test_strips_whitespace(self):
        self.assertEqual(
            track_id_from_ttml_name("  transcript_42.ttml-42.ttml  "), 42
        )


class TestCachedTrackIds(unittest.TestCase):
    """Build a fake cache tree in a temp directory; the real cache is never touched."""

    def _build(self, root, names):
        for provider, uuid, name in names:
            d = root / provider / "v4" / "ab" / "cd" / "ef" / uuid
            d.mkdir(parents=True, exist_ok=True)
            (d / name).write_text("x", encoding="utf-8")

    def test_scans_all_providers_and_dedups(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build(
                root,
                [
                    ("PodcastContent211", "u1", "transcript_111.ttml-111.ttml"),
                    ("PodcastContent221", "u2", "transcript_222.ttml-222.ttml"),
                    # The same trackId under two providers must still count once
                    ("PodcastContent221", "u3", "transcript_111.ttml-111.ttml"),
                    # Noise that must not be counted
                    ("PodcastContent221", "u4", "readme.txt"),
                ],
            )
            self.assertEqual(cached_track_ids(root), {111, 222})

    def test_missing_root_returns_empty(self):
        from pathlib import Path

        self.assertEqual(cached_track_ids(Path("/nonexistent-podx-cache")), set())

    def test_ignores_wrong_depth(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shallow = root / "PodcastContent221" / "v4"
            shallow.mkdir(parents=True)
            (shallow / "transcript_999.ttml-999.ttml").write_text("x", encoding="utf-8")
            self.assertEqual(cached_track_ids(root), set())


if __name__ == "__main__":
    unittest.main()


class TestDbAccessPreflight(unittest.TestCase):
    """The permission pre-flight: TCC or a locked screen makes open() block forever."""

    def setUp(self):
        lib._db_access_ok = None

    def tearDown(self):
        lib._db_access_ok = None

    def test_timeout_is_reported_as_no_access(self):
        with mock.patch.object(lib.Path, "exists", return_value=True), mock.patch.object(
            lib.subprocess, "run", side_effect=lib.subprocess.TimeoutExpired("cmd", 8)
        ):
            self.assertFalse(lib.check_db_access(timeout=0.1))

    def test_success_is_cached(self):
        ok = mock.Mock(returncode=0, stdout="ok\n")
        with mock.patch.object(lib.Path, "exists", return_value=True), mock.patch.object(
            lib.subprocess, "run", return_value=ok
        ) as run:
            self.assertTrue(lib.check_db_access())
            self.assertTrue(lib.check_db_access())
            self.assertEqual(run.call_count, 1, "a success is cached; do not respawn the probe")

    def test_ensure_raises_a_hint_with_next_steps(self):
        with mock.patch.object(lib, "check_db_access", return_value=False):
            with self.assertRaises(PodxError) as ctx:
                lib.ensure_db_access()
        msg = str(ctx.exception)
        self.assertIn("locked", msg)
        self.assertIn("Full Disk Access", msg)

    def test_missing_db_file_is_no_access(self):
        with mock.patch.object(lib.Path, "exists", return_value=False):
            self.assertFalse(lib.check_db_access())
