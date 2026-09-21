import re
import unittest
from datetime import datetime, timezone

import _bootstrap  # noqa: F401

from podx.library import Episode
from podx.llm import (
    Chunk,
    chunk_paragraphs,
    extract_prefixes,
    split_document,
    split_paragraph_blocks,
    strip_code_fence,
    translate_prompt,
)
from podx.render import (
    episode_metadata,
    render,
    render_markdown,
    render_paragraph_md,
    render_srt,
    render_txt,
)
from podx.ttml import parse_file

FIXED_NOW = datetime(2026, 9, 4, 10, 12, tzinfo=timezone.utc)


def make_episode():
    return Episode(
        track_id=1000760424370,
        title="Thomas Peterffy on Interactive Brokers",
        author="Bloomberg",
        pub_date=datetime(2026, 4, 9, tzinfo=timezone.utc),
        duration=3055.793,
        show_title="Odd Lots",
        collection_id=1056200096,
        clean_url="https://podcasts.apple.com/us/podcast/odd-lots/id1056200096",
    )


class TestMarkdown(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tr = parse_file(_bootstrap.SAMPLE_TTML)
        cls.ep = make_episode()

    def test_header_fields(self):
        doc = render_markdown(self.ep, self.tr, now=FIXED_NOW)
        self.assertTrue(doc.startswith("# Thomas Peterffy on Interactive Brokers\n"))
        self.assertIn("- **Show:** Odd Lots", doc)
        self.assertIn("- **Author:** Bloomberg", doc)
        self.assertIn("- **Published:** 2026-04-09", doc)
        self.assertIn("- **Duration:** 50:56", doc)
        self.assertIn("- **Language:** en", doc)
        self.assertIn(
            "- **Link:** https://podcasts.apple.com/us/podcast/odd-lots/id1056200096?i=1000760424370",
            doc,
        )
        self.assertIn("- **Exported:** 2026-09-04 10:12", doc)
        self.assertIn("\n## Transcript\n", doc)

    def test_paragraph_lines(self):
        doc = render_markdown(self.ep, self.tr, now=FIXED_NOW)
        _, body = split_document(doc)
        blocks = split_paragraph_blocks(body)
        self.assertEqual(len(blocks), 3)
        self.assertEqual(
            blocks[0], "**[00:00:00] SPEAKER_1:** Hey there, listeners. Welcome back."
        )
        self.assertEqual(blocks[1], "**[00:00:12] SPEAKER_2:** Thanks for having me.")
        # A paragraph with no ttm:agent gets no speaker label
        self.assertEqual(blocks[2], "**[00:10:00]** No speaker here.")

    def test_no_timestamps(self):
        p = self.tr.paragraphs[0]
        self.assertEqual(
            render_paragraph_md(p, timestamps=False),
            "**SPEAKER_1:** Hey there, listeners. Welcome back.",
        )

    def test_no_speakers(self):
        p = self.tr.paragraphs[0]
        self.assertEqual(
            render_paragraph_md(p, speakers=False),
            "**[00:00:00]** Hey there, listeners. Welcome back.",
        )

    def test_neither(self):
        p = self.tr.paragraphs[0]
        self.assertEqual(
            render_paragraph_md(p, timestamps=False, speakers=False),
            "Hey there, listeners. Welcome back.",
        )

    def test_paragraphs_not_merged(self):
        # Adjacent paragraphs from the same speaker are not merged
        tr = parse_file(_bootstrap.SAMPLE_TTML)
        tr.paragraphs[1].speaker = "SPEAKER_1"
        _, body = split_document(render_markdown(self.ep, tr, now=FIXED_NOW))
        self.assertEqual(len(split_paragraph_blocks(body)), 3)


class TestTxt(unittest.TestCase):
    def test_lines(self):
        tr = parse_file(_bootstrap.SAMPLE_TTML)
        out = render_txt(tr).splitlines()
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0], "[00:00:00] SPEAKER_1: Hey there, listeners. Welcome back.")
        self.assertEqual(out[1], "[00:00:12] SPEAKER_2: Thanks for having me.")
        self.assertEqual(out[2], "[00:10:00] No speaker here.")


class TestSrt(unittest.TestCase):
    def setUp(self):
        self.tr = parse_file(_bootstrap.SAMPLE_TTML)
        self.out = render_srt(self.tr)

    def test_structure(self):
        blocks = self.out.strip().split("\n\n")
        self.assertEqual(len(blocks), 3)
        for i, block in enumerate(blocks, start=1):
            lines = block.splitlines()
            self.assertEqual(lines[0], str(i))
            self.assertRegex(
                lines[1],
                r"^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}$",
            )
            self.assertTrue(lines[2].strip())

    def test_exact_times(self):
        lines = self.out.splitlines()
        self.assertEqual(lines[1], "00:00:00,060 --> 00:00:09,250")
        self.assertEqual(lines[2], "SPEAKER_1: Hey there, listeners. Welcome back.")

    def test_trailing_blank_line_between_blocks(self):
        self.assertTrue(self.out.endswith("\n"))
        self.assertNotIn("\n\n\n", self.out)

    def test_end_fallback_when_missing(self):
        self.tr.paragraphs[0].end = None
        out = render_srt(self.tr)
        # Falls back to the next paragraph's start time
        self.assertIn("00:00:00,060 --> 00:00:12,750", out)


class TestRenderDispatch(unittest.TestCase):
    def test_formats(self):
        tr = parse_file(_bootstrap.SAMPLE_TTML)
        ep = make_episode()
        self.assertIn("## Transcript", render("md", ep, tr, now=FIXED_NOW))
        self.assertIn("[00:00:00]", render("txt", ep, tr))
        self.assertIn("-->", render("srt", ep, tr))
        with self.assertRaises(ValueError):
            render("pdf", ep, tr)


class TestMetadata(unittest.TestCase):
    def test_json_fields(self):
        tr = parse_file(_bootstrap.SAMPLE_TTML)
        meta = episode_metadata(make_episode(), tr, "/tmp/x.ttml", now=FIXED_NOW)
        self.assertEqual(meta["track_id"], 1000760424370)
        self.assertEqual(meta["show"], "Odd Lots")
        self.assertEqual(meta["paragraphs"], 3)
        self.assertEqual(meta["words"], 12)
        self.assertEqual(meta["ttml_path"], "/tmp/x.ttml")
        self.assertEqual(meta["language"], "en")


class TestChunking(unittest.TestCase):
    def test_no_split_inside_paragraph(self):
        blocks = [f"**[00:00:0{i}] SPEAKER_1:** " + " ".join(["word"] * 40) for i in range(6)]
        chunks = chunk_paragraphs(blocks, max_words=100)
        self.assertGreater(len(chunks), 1)
        rejoined = "\n\n".join(c.text for c in chunks)
        self.assertEqual(rejoined, "\n\n".join(blocks))

    def test_indices_and_total(self):
        chunks = chunk_paragraphs(["a b c"] * 10, max_words=3)
        self.assertEqual([c.index for c in chunks], list(range(1, len(chunks) + 1)))
        self.assertTrue(all(c.total == len(chunks) for c in chunks))

    def test_oversized_single_paragraph_kept_whole(self):
        big = " ".join(["w"] * 5000)
        chunks = chunk_paragraphs([big], max_words=100)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].words, 5000)

    def test_empty(self):
        self.assertEqual(chunk_paragraphs([], max_words=100), [])


class TestSplitDocument(unittest.TestCase):
    def test_split(self):
        doc = "# T\n\n- **Show:** X\n\n## Transcript\n\n**[00:00:00] S:** hi\n"
        header, body = split_document(doc)
        self.assertIn("- **Show:** X", header)
        self.assertNotIn("## Transcript", header)
        self.assertEqual(body, "**[00:00:00] S:** hi")

    def test_no_marker(self):
        header, body = split_document("just text")
        self.assertEqual(header, "")
        self.assertEqual(body, "just text")


class TestPrefixes(unittest.TestCase):
    def test_extract(self):
        body = (
            "**[00:00:00] SPEAKER_1:** hello\n\n"
            "**[00:01:00]** no speaker\n\n"
            "plain text\n"
        )
        self.assertEqual(
            extract_prefixes(body),
            ["**[00:00:00] SPEAKER_1:**", "**[00:01:00]**", ""],
        )

    def test_prompt_contains_rules_and_text(self):
        chunk = Chunk(index=1, total=3, text="**[00:00:00] SPEAKER_1:** hi", words=1)
        prompt = translate_prompt(chunk, "zh", "Odd Lots")
        self.assertIn("Simplified Chinese", prompt)
        self.assertIn("`**[HH:MM:SS] SPEAKER_x:**`", prompt)
        self.assertIn("chunk 1 of 3", prompt)
        self.assertIn("**[00:00:00] SPEAKER_1:** hi", prompt)
        self.assertIn("Odd Lots", prompt)


class TestStripCodeFence(unittest.TestCase):
    def test_strips(self):
        self.assertEqual(strip_code_fence("```markdown\nhello\n```"), "hello")
        self.assertEqual(strip_code_fence("```\nhello\n```"), "hello")

    def test_leaves_plain(self):
        self.assertEqual(strip_code_fence("hello"), "hello")

    def test_leaves_inner_fence(self):
        text = "para\n\n```py\nx=1\n```"
        self.assertEqual(strip_code_fence(text), text)


class TestSrtIsValid(unittest.TestCase):
    """Whole-file SRT checks: increasing numbers, valid times, blank-line separators."""

    def test_full(self):
        tr = parse_file(_bootstrap.SAMPLE_TTML)
        out = render_srt(tr)
        pattern = re.compile(
            r"^(\d+)\n(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})\n(.+)$"
        )
        blocks = out.strip().split("\n\n")
        prev = 0
        for block in blocks:
            m = pattern.match(block)
            self.assertIsNotNone(m, block)
            num = int(m.group(1))
            self.assertEqual(num, prev + 1)
            prev = num
            self.assertLess(m.group(2), m.group(3))


class TestClaudeCommand(unittest.TestCase):
    """Only checks how the command is assembled; claude is never really run."""

    def test_command_shape(self):
        from unittest import mock

        import podx.llm as llm_mod

        with mock.patch.object(llm_mod, "claude_binary", return_value="/bin/claude"):
            self.assertEqual(
                llm_mod.build_command("sonnet"),
                [
                    "/bin/claude",
                    "-p",
                    "--no-session-persistence",
                    "--model",
                    "sonnet",
                    "--output-format",
                    "text",
                ],
            )

    def test_no_bare_flag(self):
        # --bare skips the keychain and always yields "Not logged in". Never add it.
        from unittest import mock

        import podx.llm as llm_mod

        with mock.patch.object(llm_mod, "claude_binary", return_value="/bin/claude"):
            self.assertNotIn("--bare", llm_mod.build_command("opus"))


class TestSummaryPrompts(unittest.TestCase):
    def test_brief_has_only_two_sections(self):
        from podx.llm import summarize_prompt

        prompt = summarize_prompt("body", "zh", "brief")
        self.assertIn("1. One-sentence overview", prompt)
        self.assertIn("2. Key points", prompt)
        self.assertNotIn("3. Key arguments", prompt)
        self.assertNotIn("4. Open questions", prompt)

    def test_detailed_has_four_sections(self):
        from podx.llm import summarize_prompt

        prompt = summarize_prompt("body", "zh", "detailed")
        for marker in (
            "1. One-sentence overview",
            "2. Key points",
            "3. Key arguments",
            "4. Open questions",
        ):
            self.assertIn(marker, prompt)
        # The summary is still requested in the target language.
        self.assertIn("Simplified Chinese", prompt)

    def test_language_name(self):
        from podx.llm import language_name

        self.assertEqual(language_name("zh"), "Simplified Chinese")
        self.assertEqual(language_name("ja"), "Japanese")
        self.assertEqual(language_name("en"), "English")
        self.assertEqual(language_name("xx"), "xx")


class TestSnapTimestamps(unittest.TestCase):
    """[HH:MM:SS] in a summary is snapped onto a real paragraph start time."""

    VALID = [0, 300, 600, 3600]  # 00:00:00 / 00:05:00 / 00:10:00 / 01:00:00

    def snap(self, text, tolerance=90.0):
        from podx.llm import snap_timestamps

        return snap_timestamps(text, self.VALID, tolerance)

    def test_exact_match_unchanged(self):
        out, bad = self.snap("Point one [00:05:00].")
        self.assertEqual(out, "Point one [00:05:00].")
        self.assertEqual(bad, [])

    def test_within_tolerance_snapped(self):
        # 00:05:45 is 45s from 00:05:00, inside the 90s tolerance, so it snaps
        out, bad = self.snap("Point [00:05:45].")
        self.assertEqual(out, "Point [00:05:00].")
        self.assertEqual(bad, [])

    def test_snaps_to_nearest_not_earlier(self):
        # 00:09:30 is nearer 00:10:00 (30s) than 00:05:00 (270s)
        out, _ = self.snap("Point [00:09:30].")
        self.assertEqual(out, "Point [00:10:00].")

    def test_boundary_exactly_90s_snapped(self):
        out, bad = self.snap("Point [00:06:30].")  # exactly 90s from 00:05:00
        self.assertEqual(out, "Point [00:05:00].")
        self.assertEqual(bad, [])

    def test_beyond_tolerance_left_alone(self):
        # 00:32:53 is 1373s from the nearest (00:10:00): kept as-is and reported
        out, bad = self.snap("Point [00:32:53].")
        self.assertEqual(out, "Point [00:32:53].")
        self.assertEqual(bad, ["[00:32:53]"])

    def test_mixed(self):
        out, bad = self.snap("a [00:00:00] b [00:05:20] c [00:45:00] d [01:00:00]")
        self.assertEqual(out, "a [00:00:00] b [00:05:00] c [00:45:00] d [01:00:00]")
        self.assertEqual(bad, ["[00:45:00]"])

    def test_unmatched_reported_once(self):
        out, bad = self.snap("[00:45:00] and [00:45:00]")
        self.assertEqual(bad, ["[00:45:00]"])
        self.assertEqual(out, "[00:45:00] and [00:45:00]")

    def test_no_valid_times_is_noop(self):
        from podx.llm import snap_timestamps

        out, bad = snap_timestamps("Point [00:05:45].", [])
        self.assertEqual(out, "Point [00:05:45].")
        self.assertEqual(bad, [])

    def test_non_timestamp_text_untouched(self):
        # Non-ASCII text around the timestamps must survive untouched.
        text = "Price is [1234] dollars \u2014 see [00:05:00]"
        out, bad = self.snap(text)
        self.assertEqual(out, text)
        self.assertEqual(bad, [])


class TestParagraphStartSeconds(unittest.TestCase):
    def test_from_rendered_body(self):
        from podx.llm import paragraph_start_seconds

        tr = parse_file(_bootstrap.SAMPLE_TTML)
        _, body = split_document(render_markdown(make_episode(), tr, now=FIXED_NOW))
        self.assertEqual(paragraph_start_seconds(body), [0, 12, 600])

    def test_ignores_paragraphs_without_prefix(self):
        from podx.llm import paragraph_start_seconds

        self.assertEqual(paragraph_start_seconds("plain para\n\n**[00:02:00] S:** x"), [120])


if __name__ == "__main__":
    unittest.main()


class TestOriginalNamesRule(unittest.TestCase):
    """Original names in parentheses only when the output is in another language.

    An English summary of an English episode used to come out as
    "Francis Fukuyama (Francis Fukuyama)" because the rule was unconditional.
    """

    RULE = "original name in parentheses"

    def test_same_language_summary_has_no_rule(self):
        from podx.llm import summarize_prompt, reduce_summary_prompt

        self.assertNotIn(self.RULE, summarize_prompt("body", "en", "brief", source_lang="en"))
        self.assertNotIn(self.RULE, reduce_summary_prompt("n", "en", "brief", source_lang="en"))

    def test_region_variants_count_as_the_same_language(self):
        from podx.llm import summarize_prompt

        self.assertNotIn(self.RULE, summarize_prompt("body", "en", "brief", source_lang="en-US"))

    def test_cross_language_summary_keeps_the_rule(self):
        from podx.llm import summarize_prompt, reduce_summary_prompt

        self.assertIn(self.RULE, summarize_prompt("body", "zh", "brief", source_lang="en"))
        self.assertIn(self.RULE, reduce_summary_prompt("n", "zh", "brief", source_lang="en"))

    def test_translate_rules_stay_numbered_without_gaps(self):
        from podx.llm import Chunk, translate_prompt

        chunk = Chunk(index=1, total=1, text="x", words=1)
        same = translate_prompt(chunk, "en", source_lang="en")
        other = translate_prompt(chunk, "zh", source_lang="en")
        self.assertNotIn(self.RULE, same)
        self.assertIn(self.RULE, other)
        for prompt, count in ((same, 5), (other, 6)):
            numbers = [int(l.split(".")[0]) for l in prompt.splitlines() if l[:1].isdigit() and ". " in l]
            self.assertEqual(numbers, list(range(1, count + 1)))

    def test_source_language_is_read_from_the_header(self):
        from podx.llm import source_language

        self.assertEqual(source_language("# T\n\n- **Language:** ja\n"), "ja")
        self.assertEqual(source_language("# T\n"), "en")  # older files had no line
