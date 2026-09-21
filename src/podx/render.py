"""Paragraphs into markdown / txt / srt."""

from __future__ import annotations

from datetime import datetime

from .library import Episode, format_duration
from .ttml import Paragraph, Transcript, format_srt_time, format_timestamp

FORMATS = ("md", "txt", "srt")
FORMAT_EXTENSIONS = {"md": ".md", "txt": ".txt", "srt": ".srt"}


def _prefix(par: Paragraph, timestamps: bool, speakers: bool) -> str:
    """A paragraph prefix such as `[00:00:00] SPEAKER_1:` (without markdown bold)."""
    parts: list[str] = []
    if timestamps:
        parts.append(f"[{format_timestamp(par.start)}]")
    if speakers and par.speaker:
        parts.append(f"{par.speaker}:")
    return " ".join(parts)


def render_paragraph_md(par: Paragraph, timestamps: bool = True, speakers: bool = True) -> str:
    prefix = _prefix(par, timestamps, speakers)
    if not prefix:
        return par.text
    return f"**{prefix}** {par.text}"


def render_header(episode: Episode, transcript: Transcript, now: datetime | None = None) -> str:
    now = now or datetime.now().astimezone()
    published = episode.pub_date.strftime("%Y-%m-%d") if episode.pub_date else "—"
    duration = format_duration(episode.duration or transcript.duration) or "—"
    lines = [
        f"# {episode.title or episode.track_id}",
        "",
        f"- **Show:** {episode.show_title or '—'}",
        f"- **Author:** {episode.author or episode.show_author or '—'}",
        f"- **Published:** {published}",
        f"- **Duration:** {duration}",
        f"- **Language:** {transcript.language or '—'}",
        f"- **Link:** {episode.url or '—'}",
        f"- **Exported:** {now.strftime('%Y-%m-%d %H:%M %Z')}",
    ]
    return "\n".join(lines)


def render_markdown(
    episode: Episode,
    transcript: Transcript,
    timestamps: bool = True,
    speakers: bool = True,
    now: datetime | None = None,
) -> str:
    body = [render_paragraph_md(p, timestamps, speakers) for p in transcript.paragraphs]
    return (
        render_header(episode, transcript, now)
        + "\n\n## Transcript\n\n"
        + "\n\n".join(body)
        + "\n"
    )


def render_txt(
    transcript: Transcript, timestamps: bool = True, speakers: bool = True
) -> str:
    lines = []
    for par in transcript.paragraphs:
        prefix = _prefix(par, timestamps, speakers)
        lines.append(f"{prefix} {par.text}".strip() if prefix else par.text)
    return "\n".join(lines) + "\n"


def render_srt(transcript: Transcript, speakers: bool = True) -> str:
    blocks = []
    paragraphs = transcript.paragraphs
    for index, par in enumerate(paragraphs, start=1):
        start = par.start if par.start is not None else 0.0
        end = par.end
        if end is None or end <= start:
            # With no end time, fall back to the next paragraph's start, else +2s
            nxt = paragraphs[index].start if index < len(paragraphs) else None
            end = nxt if nxt is not None and nxt > start else start + 2.0
        text = f"{par.speaker}: {par.text}" if (speakers and par.speaker) else par.text
        blocks.append(
            f"{index}\n{format_srt_time(start)} --> {format_srt_time(end)}\n{text}\n"
        )
    return "\n".join(blocks)


def render(
    fmt: str,
    episode: Episode,
    transcript: Transcript,
    timestamps: bool = True,
    speakers: bool = True,
    now: datetime | None = None,
) -> str:
    if fmt == "md":
        return render_markdown(episode, transcript, timestamps, speakers, now)
    if fmt == "txt":
        return render_txt(transcript, timestamps, speakers)
    if fmt == "srt":
        return render_srt(transcript, speakers)
    raise ValueError(f"unknown format: {fmt}")


def episode_metadata(
    episode: Episode, transcript: Transcript, ttml_path, now: datetime | None = None
) -> dict:
    now = now or datetime.now().astimezone()
    return {
        "track_id": episode.track_id,
        "title": episode.title,
        "show": episode.show_title,
        "author": episode.author or episode.show_author,
        "collection_id": episode.collection_id,
        "published": episode.pub_date.isoformat() if episode.pub_date else None,
        "duration_seconds": episode.duration,
        "language": transcript.language,
        "link": episode.url,
        "paragraphs": len(transcript.paragraphs),
        "words": transcript.word_count(),
        "ttml_path": str(ttml_path) if ttml_path else None,
        "exported_at": now.isoformat(),
    }
