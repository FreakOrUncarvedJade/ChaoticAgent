from pathlib import Path

from kb_service.chunking import chunk_markdown

FIXTURES = Path(__file__).parent / "fixtures" / "sop"


def test_splits_by_headings_and_keeps_breadcrumb():
    text = (FIXTURES / "complaint.md").read_text(encoding="utf-8")
    chunks = chunk_markdown("complaint.md", text)
    headings = {chunk.heading for chunk in chunks}
    assert "受理" in headings
    assert "升级路径" in headings
    assert all(chunk.content.startswith("【") for chunk in chunks)


def test_chunk_ids_are_deterministic():
    text = (FIXTURES / "complaint.md").read_text(encoding="utf-8")
    first = [chunk.chunk_id for chunk in chunk_markdown("complaint.md", text)]
    second = [chunk.chunk_id for chunk in chunk_markdown("complaint.md", text)]
    assert first == second
    assert len(set(first)) == len(first)


def test_long_section_is_split_with_overlap():
    long_text = "# T\n\n## 长节\n\n" + ("甲乙丙丁" * 200)
    chunks = chunk_markdown("long.md", long_text, max_chars=100, overlap=20)
    assert len(chunks) > 1
    assert all(len(chunk.content) <= 120 for chunk in chunks)


def test_empty_document_returns_no_chunks():
    assert chunk_markdown("empty.md", "") == []