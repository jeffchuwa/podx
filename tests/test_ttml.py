import unittest

import _bootstrap  # noqa: F401  (puts src/ on sys.path)

from podx import PodxError
from podx.ttml import (
    format_srt_time,
    format_timestamp,
    parse_file,
    parse_string,
    parse_time,
)


class TestParseTime(unittest.TestCase):
    def test_five_clock_formats(self):
        # The five clock formats that have to be supported
        self.assertAlmostEqual(parse_time("0.060"), 0.060)          # S.mmm
        self.assertAlmostEqual(parse_time("12.750"), 12.750)        # SS.mmm
        self.assertAlmostEqual(parse_time("9:59.125"), 599.125)     # M:SS.mmm
        self.assertAlmostEqual(parse_time("10:00.000"), 600.0)      # MM:SS.mmm
        self.assertAlmostEqual(parse_time("1:01:01.500"), 3661.5)   # H:MM:SS.mmm

    def test_no_fraction(self):
        self.assertAlmostEqual(parse_time("5"), 5.0)
        self.assertAlmostEqual(parse_time("2:03"), 123.0)
        self.assertAlmostEqual(parse_time("1:00:00"), 3600.0)

    def test_offset_time(self):
        self.assertAlmostEqual(parse_time("12.5s"), 12.5)
        self.assertAlmostEqual(parse_time("300ms"), 0.3)
        self.assertAlmostEqual(parse_time("2m"), 120.0)
        self.assertAlmostEqual(parse_time("1h"), 3600.0)

    def test_bad_values(self):
        for bad in (None, "", "   ", "abc", "1:2:3:4"):
            self.assertIsNone(parse_time(bad), bad)


class TestFormatting(unittest.TestCase):
    def test_timestamp(self):
        self.assertEqual(format_timestamp(0), "00:00:00")
        self.assertEqual(format_timestamp(0.06), "00:00:00")
        self.assertEqual(format_timestamp(599.9), "00:09:59")
        self.assertEqual(format_timestamp(3661.5), "01:01:01")
        self.assertEqual(format_timestamp(None), "00:00:00")
        self.assertEqual(format_timestamp(-5), "00:00:00")

    def test_srt_time(self):
        self.assertEqual(format_srt_time(0.06), "00:00:00,060")
        self.assertEqual(format_srt_time(599.125), "00:09:59,125")
        self.assertEqual(format_srt_time(3661.5), "01:01:01,500")


class TestParseFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tr = parse_file(_bootstrap.SAMPLE_TTML)

    def test_language_and_duration(self):
        self.assertEqual(self.tr.language, "en")
        self.assertAlmostEqual(self.tr.duration, 3661.5)

    def test_paragraph_count(self):
        self.assertEqual(len(self.tr), 3)

    def test_words_joined_with_single_space(self):
        self.assertEqual(
            self.tr.paragraphs[0].text, "Hey there, listeners. Welcome back."
        )
        self.assertEqual(self.tr.paragraphs[1].text, "Thanks for having me.")
        self.assertEqual(self.tr.paragraphs[2].text, "No speaker here.")

    def test_speakers(self):
        self.assertEqual(self.tr.paragraphs[0].speaker, "SPEAKER_1")
        self.assertEqual(self.tr.paragraphs[1].speaker, "SPEAKER_2")
        self.assertIsNone(self.tr.paragraphs[2].speaker)

    def test_times(self):
        self.assertAlmostEqual(self.tr.paragraphs[0].start, 0.060)
        self.assertAlmostEqual(self.tr.paragraphs[0].end, 9.250)
        self.assertAlmostEqual(self.tr.paragraphs[1].start, 12.750)
        self.assertAlmostEqual(self.tr.paragraphs[1].end, 599.125)
        self.assertAlmostEqual(self.tr.paragraphs[2].start, 600.0)
        self.assertAlmostEqual(self.tr.paragraphs[2].end, 3661.5)

    def test_timestamp_property(self):
        self.assertEqual(self.tr.paragraphs[0].timestamp, "00:00:00")
        self.assertEqual(self.tr.paragraphs[2].timestamp, "00:10:00")

    def test_word_count(self):
        self.assertEqual(self.tr.word_count(), 5 + 4 + 3)


class TestParseErrors(unittest.TestCase):
    def test_malformed_xml(self):
        with self.assertRaises(PodxError):
            parse_string("<tt><body>")

    def test_empty_body(self):
        doc = (
            '<tt xmlns="http://www.w3.org/ns/ttml" xml:lang="en">'
            "<body dur=\"1.0\"><div/></body></tt>"
        )
        with self.assertRaises(PodxError):
            parse_string(doc)

    def test_namespace_aware(self):
        # A <p> outside the TTML namespace is not a paragraph
        doc = "<tt xml:lang='en'><body><div><p>nope</p></div></body></tt>"
        with self.assertRaises(PodxError):
            parse_string(doc)


if __name__ == "__main__":
    unittest.main()
