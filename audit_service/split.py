"""确定性切片：Markdown 标题优先，其次章节条标记，最后按段落与长度切分。"""

import re

from audit_service.schemas import Section

MAX_SECTION_CHARS = 3000
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_CHAPTER_RE = re.compile(
    r"^\s*(第\s*[一二三四五六七八九十百零〇\d]+\s*[章节条]|[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）)"
)


def _chunk(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    buf = ""
    for paragraph in [p for p in text.split("\n\n") if p.strip()]:
        if len(paragraph) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.extend(paragraph[i : i + max_chars] for i in range(0, len(paragraph), max_chars))
            continue
        candidate = f"{buf}\n\n{paragraph}" if buf else paragraph
        if len(candidate) <= max_chars:
            buf = candidate
        else:
            chunks.append(buf)
            buf = paragraph
    if buf:
        chunks.append(buf)
    return chunks


def split_sections(text: str, *, max_chars: int = MAX_SECTION_CHARS) -> list[Section]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    lines = normalized.split("\n")
    use_heading = any(_HEADING_RE.match(line) for line in lines)
    sections: list[Section] = []
    heading, kind = "", "paragraph"
    body: list[str] = []

    def flush() -> None:
        nonlocal body
        content = "\n".join(body).strip()
        body = []
        if not content:
            # 标题后无正文时仍保留该标题自身的原文，避免首个标题被后续标题覆盖而丢失。
            if heading:
                sections.append(Section(order=len(sections) + 1, heading=heading, text=heading, kind=kind))
            return
        for piece in _chunk(content, max_chars):
            sections.append(Section(order=len(sections) + 1, heading=heading, text=piece, kind=kind))

    for line in lines:
        match = _HEADING_RE.match(line)
        if match:
            flush()
            heading, kind = match.group(2).strip(), "chapter"
            continue
        if not use_heading and _CHAPTER_RE.match(line):
            flush()
            heading, kind = line.strip(), "article"
            continue
        body.append(line)
    flush()

    if not sections:
        sections = [
            Section(order=index + 1, text=piece)
            for index, piece in enumerate(_chunk(normalized, max_chars))
        ]
    return sections
