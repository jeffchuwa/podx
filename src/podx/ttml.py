"""TTML into structured paragraphs.

Apple's layout: a `<p ttm:agent="SPEAKER_1">` holds sentence spans, and each sentence
holds word spans. There is no whitespace between the words, so they have to be joined
with a single space.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from . import PodxError

TTML_NS = "http://www.w3.org/ns/ttml"
TTM_NS = "http://www.w3.org/ns/ttml#metadata"
XML_NS = "http://www.w3.org/XML/1998/namespace"
PODCASTS_NS = "http://podcasts.apple.com/transcript-ttml-internal"

_P = f"{{{TTML_NS}}}p"
_SPAN = f"{{{TTML_NS}}}span"
_BODY = f"{{{TTML_NS}}}body"
_AGENT = f"{{{TTM_NS}}}agent"
_LANG = f"{{{XML_NS}}}lang"
_UNIT = f"{{{PODCASTS_NS}}}unit"

# S.mmm / SS.mmm / M:SS.mmm / MM:SS.mmm / H:MM:SS.mmm (the fraction is optional)
_CLOCK_RE = re.compile(r"^(?:(?:(\d+):)?(\d+):)?(\d+)(?:\.(\d+))?$")
# TTML offset-time is also accepted: `12.5s`, `300ms`, `2m`, `1h` (`120f` frames is ignored)
_OFFSET_RE = re.compile(r"^(\d+(?:\.\d+)?)(h|m|s|ms)$")


def parse_time(value: str | None) -> float | None:
    """Parse a TTML time string into seconds. Returns None if it cannot be parsed."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None

    m = _OFFSET_RE.match(s)
    if m:
        num = float(m.group(1))
        unit = m.group(2)
        return num * {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}[unit]

    m = _CLOCK_RE.match(s)
    if not m:
        return None
    hours, minutes, seconds, frac = m.groups()
    total = float(seconds)
    if minutes:
        total += int(minutes) * 60
    if hours:
        total += int(hours) * 3600
    if frac:
        total += float(f"0.{frac}")
    return total


def format_timestamp(seconds: float | None) -> str:
    """Seconds to `HH:MM:SS`."""
    if seconds is None:
        seconds = 0.0
    if seconds < 0:
        seconds = 0.0
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_srt_time(seconds: float | None) -> str:
    """Seconds to `HH:MM:SS,mmm`."""
    if seconds is None:
        seconds = 0.0
    if seconds < 0:
        seconds = 0.0
    millis_total = int(round(seconds * 1000))
    millis = millis_total % 1000
    total = millis_total // 1000
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


@dataclass
class Paragraph:
    start: float | None
    end: float | None
    speaker: str | None
    text: str

    @property
    def timestamp(self) -> str:
        return format_timestamp(self.start)


@dataclass
class Transcript:
    language: str
    duration: float | None
    paragraphs: list[Paragraph]
    source: Path | None = None

    def __len__(self) -> int:
        return len(self.paragraphs)

    def word_count(self) -> int:
        return sum(len(p.text.split()) for p in self.paragraphs)


def _collect_text(element: ET.Element) -> str:
    """Join the words and sentences inside one <p> into a single line of text.

    Each node's own text and each child's tail are visited exactly once, so nothing
    is duplicated.
    """
    pieces: list[str] = []

    def walk(node: ET.Element) -> None:
        if node.text and node.text.strip():
            pieces.append(node.text.strip())
        for child in node:
            walk(child)
            if child.tail and child.tail.strip():
                pieces.append(child.tail.strip())

    walk(element)
    return re.sub(r"\s+", " ", " ".join(pieces)).strip()


def parse_string(data: str, source: Path | None = None) -> Transcript:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise PodxError(f"Could not parse the transcript file ({exc}). Reopen the Transcript panel in the "
            "Podcasts app.") from exc
    return _from_root(root, source)


def parse_file(path: Path) -> Transcript:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise PodxError(f"Could not read the transcript file {path} ({exc}). Check its permissions.") from exc
    return parse_string(text, source=path)


def _from_root(root: ET.Element, source: Path | None) -> Transcript:
    language = root.get(_LANG) or ""
    body = root.find(_BODY)
    duration = parse_time(body.get("dur")) if body is not None else None

    paragraphs: list[Paragraph] = []
    for p in root.iter(_P):
        text = _collect_text(p)
        if not text:
            continue
        agent = p.get(_AGENT)
        if not language:
            language = p.get(_LANG) or ""
        paragraphs.append(
            Paragraph(
                start=parse_time(p.get("begin")),
                end=parse_time(p.get("end")),
                speaker=agent or None,
                text=text,
            )
        )

    if not paragraphs:
        raise PodxError("That transcript file has no usable paragraphs. Reopen the Transcript panel in the "
            "Podcasts app.")

    return Transcript(
        language=language or "en",
        duration=duration,
        paragraphs=paragraphs,
        source=Path(source) if source else None,
    )
