import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

_HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*$")


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    content: str
    source: str
    heading: str


def _split_long(text: str, max_chars: int, overlap: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    parts: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chars)
        parts.append(text[start:end])
        if end == len(text):
            break
        start = max(end - overlap, start + 1)
    return parts


def chunk_markdown(
    source: str, text: str, *, max_chars: int = 400, overlap: int = 50
) -> list[Chunk]:
    title = Path(source).stem
    h2 = ""
    h3 = ""
    body: list[str] = []
    chunks: list[Chunk] = []
    index = 0

    def flush() -> None:
        nonlocal index
        content = "\n".join(body).strip()
        body.clear()
        if not content:
            return
        heading = " / ".join(part for part in (h2, h3) if part) or title
        prefix = f"【{title}·{heading}】" if heading != title else f"【{title}】"
        for piece in _split_long(content, max_chars, overlap):
            raw = f"{source}#{heading}#{index}#{piece}"
            chunk_id = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
            chunks.append(Chunk(chunk_id, prefix + piece, source, heading))
            index += 1

    for line in text.splitlines():
        match = _HEADING.match(line)
        if not match:
            body.append(line)
            continue
        flush()
        level = len(match.group(1))
        name = match.group(2).strip()
        if level == 1:
            title, h2, h3 = name, "", ""
        elif level == 2:
            h2, h3 = name, ""
        else:
            h3 = name
    flush()
    return chunks