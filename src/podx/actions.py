"""The logic behind export / translate / summarize. Progress goes to a `log(str)` callback.

The CLI passes `lambda s: print(s, file=sys.stderr)`; the server passes a function that
appends to a Job's log buffer. This module prints nothing and decides no exit codes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import EXIT_LLM, PodxError
from . import library as lib
from . import config, llm, paths, render, ttml, watch

Log = Callable[[str], None]


def _noop(_message: str) -> None:
    return None


def output_root() -> Path:
    """Where episode folders are created. See podx.paths for how this is resolved."""
    return paths.output_root()


# --------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------

@dataclass
class ExportResult:
    episode: lib.Episode
    transcript: ttml.Transcript
    out_dir: Path
    path: Path
    meta_path: Path
    ttml_path: Path
    reused: bool = False


@dataclass
class LLMResult:
    kind: str  # "summary" | "translation"
    title: str
    out_dir: Path
    path: Path
    source: Path
    chunks: int = 0
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------

def output_dir_for(episode: lib.Episode, out: str | Path | None = None) -> Path:
    base = Path(out).expanduser() if out else output_root() / episode.output_dirname
    base.mkdir(parents=True, exist_ok=True)
    return base.resolve()


def write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path.resolve()


def resolve(target: str | None, title: str | None = None) -> lib.Episode:
    with lib.open_db() as conn:
        return lib.resolve_episode(conn, target, title)


def load_transcript(
    episode: lib.Episode, wait: int, log: Log = _noop, on_tick=None
) -> tuple[ttml.Transcript, Path]:
    path = episode.find_ttml()
    if path is None:
        path = watch.wait_for_ttml(episode, seconds=wait, log=log, on_tick=on_tick)
    return ttml.parse_file(path), path


# --------------------------------------------------------------------------
# export
# --------------------------------------------------------------------------

def run_export(
    target: str | None,
    *,
    title: str | None = None,
    out_dir: str | Path | None = None,
    fmt: str = "md",
    timestamps: bool = True,
    speakers: bool = True,
    wait: int = watch.DEFAULT_WAIT,
    log: Log = _noop,
    on_tick=None,
) -> ExportResult:
    episode = resolve(target, title)
    transcript, ttml_path = load_transcript(episode, wait, log, on_tick)
    now = datetime.now().astimezone()

    target_dir = output_dir_for(episode, out_dir)
    ext = render.FORMAT_EXTENSIONS[fmt]
    body = render.render(
        fmt, episode, transcript, timestamps=timestamps, speakers=speakers, now=now
    )
    path = write_text(target_dir / f"transcript{ext}", body)

    meta = render.episode_metadata(episode, transcript, ttml_path, now)
    meta_path = write_text(
        target_dir / "episode.json", json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
    )

    log(
        f"Exported {len(transcript.paragraphs)} paragraphs, about "
        f"{transcript.word_count()} words (source: {ttml_path})"
    )
    return ExportResult(
        episode=episode,
        transcript=transcript,
        out_dir=target_dir,
        path=path,
        meta_path=meta_path,
        ttml_path=ttml_path,
    )


# --------------------------------------------------------------------------
# Give translate / summarize a transcript.md to work from
# --------------------------------------------------------------------------

def ensure_transcript_md(
    target: str | None,
    *,
    title: str | None = None,
    out_dir: str | Path | None = None,
    wait: int = watch.DEFAULT_WAIT,
    log: Log = _noop,
    on_tick=None,
) -> tuple[Path, Path, str]:
    """Return (path to transcript.md, output directory, episode title).

    A path to a .md file is used as-is. Otherwise look the episode up, reuse an
    existing transcript.md if there is one, and export it if there is not.
    """
    if target and not title:
        candidate = Path(target).expanduser()
        if candidate.suffix.lower() in (".md", ".markdown", ".txt") and candidate.is_file():
            base = (
                Path(out_dir).expanduser().resolve() if out_dir else candidate.parent.resolve()
            )
            base.mkdir(parents=True, exist_ok=True)
            found_title = ""
            meta_file = candidate.parent / "episode.json"
            if meta_file.is_file():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                    found_title = meta.get("title") or ""
                except (OSError, json.JSONDecodeError):
                    found_title = ""
            return candidate.resolve(), base, found_title

    episode = resolve(target, title)
    base = output_dir_for(episode, out_dir)
    md_path = base / "transcript.md"
    if not md_path.is_file():
        transcript, ttml_path = load_transcript(episode, wait, log, on_tick)
        now = datetime.now().astimezone()
        write_text(md_path, render.render_markdown(episode, transcript, now=now))
        write_text(
            base / "episode.json",
            json.dumps(
                render.episode_metadata(episode, transcript, ttml_path, now),
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )
        log(f"Exported transcript: {md_path}")
    else:
        log(f"Reusing existing transcript: {md_path}")
    return md_path.resolve(), base, episode.title


# --------------------------------------------------------------------------
# translate
# --------------------------------------------------------------------------

def run_translate(
    target: str | None,
    *,
    title: str | None = None,
    out_dir: str | Path | None = None,
    to: str = "en",
    model: str = llm.DEFAULT_TRANSLATE_MODEL,
    wait: int = watch.DEFAULT_WAIT,
    max_chunks: int = 0,
    log: Log = _noop,
) -> LLMResult:
    # Check the provider before exporting, not after.
    llm.ensure_ready()
    md_path, base, show_title = ensure_transcript_md(
        target, title=title, out_dir=out_dir, wait=wait, log=log
    )
    text = md_path.read_text(encoding="utf-8")
    header, body = llm.split_document(text)
    source_lang = llm.source_language(header)

    blocks = llm.split_paragraph_blocks(body)
    chunks = llm.chunk_paragraphs(blocks, llm.TRANSLATE_CHUNK_WORDS)
    if max_chunks and max_chunks > 0:
        chunks = chunks[:max_chunks]
        log(f"Only processing the first {len(chunks)} chunks (--max-chunks).")

    out_path = base / f"translation.{to}.md"
    partial_path = base / f"translation.{to}.md.partial"

    done: list[str] = []
    try:
        for chunk in chunks:
            log(f"[{chunk.index}/{chunk.total}] Translating ({chunk.words} words)...")
            result = llm.strip_code_fence(
                llm.call_with_retry(
                    llm.translate_prompt(chunk, to, show_title, source_lang),
                    model,
                    label=f"[{chunk.index}/{chunk.total}] ",
                    log=log,
                )
            )
            done.append(result)
            partial_path.write_text("\n\n".join(done) + "\n", encoding="utf-8")
    except PodxError as exc:
        if done:
            log(
                f"Finished {len(done)} of {len(chunks)} chunks; "
                f"the partial result is kept at {partial_path}"
            )
        raise PodxError(
            f"{exc.message} (finished {len(done)} of {len(chunks)} chunks)",
            EXIT_LLM,
            retryable=exc.retryable,
        ) from exc

    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    header_out = header if header else f"# {show_title or md_path.stem}"
    doc = (
        header_out
        + f"\n- **Translated:** {stamp} ({model})\n"
        + "\n## Translation\n\n"
        + "\n\n".join(done)
        + "\n"
    )
    written = write_text(out_path, doc)
    if partial_path.exists():
        partial_path.unlink()
    return LLMResult(
        kind="translation",
        title=show_title,
        out_dir=base,
        path=written,
        source=md_path,
        chunks=len(chunks),
    )


# --------------------------------------------------------------------------
# summarize
# --------------------------------------------------------------------------

def run_summarize(
    target: str | None,
    *,
    title: str | None = None,
    out_dir: str | Path | None = None,
    lang: str | None = None,
    style: str = "detailed",
    model: str = llm.DEFAULT_SUMMARIZE_MODEL,
    wait: int = watch.DEFAULT_WAIT,
    log: Log = _noop,
) -> LLMResult:
    # Check the provider before exporting, not after.
    llm.ensure_ready()
    md_path, base, show_title = ensure_transcript_md(
        target, title=title, out_dir=out_dir, wait=wait, log=log
    )
    # No language asked for means the one saved in Settings (English by default).
    lang = (lang or config.summary_lang()).lower()
    text = md_path.read_text(encoding="utf-8")
    header, body = llm.split_document(text)
    source_lang = llm.source_language(header)
    blocks = llm.split_paragraph_blocks(body)
    total_words = sum(len(b.split()) for b in blocks)
    chunk_count = 1

    if total_words <= llm.SUMMARY_SINGLE_PASS_WORDS:
        log(f"About {total_words} words; summarising in a single pass...")
        summary = llm.strip_code_fence(
            llm.call_with_retry(
                llm.summarize_prompt(body, lang, style, show_title, source_lang), model, log=log
            )
        )
    else:
        chunks = llm.chunk_paragraphs(blocks, llm.SUMMARY_CHUNK_WORDS)
        chunk_count = len(chunks)
        log(f"About {total_words} words; taking section notes across {len(chunks)} chunks...")
        notes: list[str] = []
        partial_path = base / f"summary.{lang}.md.partial"
        try:
            for chunk in chunks:
                log(f"[{chunk.index}/{chunk.total}] Extracting key points ({chunk.words} words)...")
                notes.append(
                    llm.strip_code_fence(
                        llm.call_with_retry(
                            llm.map_summary_prompt(chunk, lang, show_title),
                            model,
                            label=f"[{chunk.index}/{chunk.total}] ",
                            log=log,
                        )
                    )
                )
                partial_path.write_text("\n\n".join(notes) + "\n", encoding="utf-8")
        except PodxError as exc:
            if notes:
                log(
                    f"Finished {len(notes)} of {len(chunks)} chunks; "
                    f"the partial result is kept at {partial_path}"
                )
            raise PodxError(
                f"{exc.message} (finished {len(notes)} of {len(chunks)} chunks)",
                EXIT_LLM,
                retryable=exc.retryable,
            ) from exc
        log("Merging into the final summary...")
        summary = llm.strip_code_fence(
            llm.call_with_retry(
                llm.reduce_summary_prompt(
                    "\n\n".join(notes), lang, style, show_title, source_lang
                ),
                model,
                log=log,
            )
        )
        if partial_path.exists():
            partial_path.unlink()

    # Models occasionally emit an [HH:MM:SS] that is not in the source; snap those
    # onto real paragraph start times.
    summary, unmatched = llm.snap_timestamps(summary, llm.paragraph_start_seconds(body))
    warnings: list[str] = []
    if unmatched:
        warning = (
            f"Warning: {len(unmatched)} timestamps have no matching paragraph in the "
            f"source (off by more than {int(llm.SNAP_TOLERANCE)} seconds) and were kept "
            f"as-is: {', '.join(unmatched)}"
        )
        warnings.append(warning)
        log(warning)

    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    header_out = header if header else f"# {show_title or md_path.stem}"
    doc = (
        header_out
        + f"\n- **Summarized:** {stamp} ({model}, {style})\n\n"
        + summary
        + "\n"
    )
    written = write_text(base / f"summary.{lang}.md", doc)
    return LLMResult(
        kind="summary",
        title=show_title,
        out_dir=base,
        path=written,
        source=md_path,
        chunks=chunk_count,
        warnings=warnings,
    )


# --------------------------------------------------------------------------
# The whole pipeline: export, then optionally summarize and translate.
#
# Both front ends run this - the `podx run` command and the job queue behind the
# web interface - so the sequence and its logging live in exactly one place.
# --------------------------------------------------------------------------

def run_pipeline(
    target: str | None,
    *,
    summarize: bool = False,
    translate: bool = False,
    force_export: bool = True,
    summary_lang: str | None = None,
    summary_style: str = "detailed",
    summary_model: str = llm.DEFAULT_SUMMARIZE_MODEL,
    translate_to: str = "en",
    translate_model: str = llm.DEFAULT_TRANSLATE_MODEL,
    wait: int = watch.DEFAULT_WAIT,
    log: Log = _noop,
    on_episode=None,
    on_output=None,
    on_tick=None,
) -> None:
    if summarize or translate:
        # Fail before the export rather than after it.
        llm.ensure_ready()

    def emit(kind: str, path) -> None:
        if on_output is not None:
            on_output(kind, path)

    episode = resolve(target)
    if on_episode is not None:
        on_episode(episode)
    log(f"Found: {episode.show_title} - {episode.title}")

    out_dir = output_dir_for(episode)
    transcript_md = out_dir / "transcript.md"

    if force_export or not transcript_md.is_file():
        log("Exporting the transcript...")
        result = run_export(
            str(episode.track_id),
            out_dir=out_dir,
            wait=wait,
            log=log,
            on_tick=on_tick,
        )
        emit("transcript", result.path)
    else:
        log(f"Reusing existing transcript: {transcript_md}")
        emit("transcript", transcript_md)

    if summarize:
        log(f"Summarising ({summary_model} / {summary_style})...")
        res = run_summarize(
            str(transcript_md),
            out_dir=out_dir,
            lang=summary_lang,
            style=summary_style,
            model=summary_model,
            wait=wait,
            log=log,
        )
        emit("summary", res.path)
        log(f"Summary written: {res.path}")

    if translate:
        log(f"Translating ({translate_model} into {translate_to})...")
        res = run_translate(
            str(transcript_md),
            out_dir=out_dir,
            to=translate_to,
            model=translate_model,
            wait=wait,
            log=log,
        )
        emit("translation", res.path)
        log(f"Translation written: {res.path}")

    log("All done.")
