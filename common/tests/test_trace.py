import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from common.config import Settings
from common.errors import NotFoundError
from common.models import TraceSpan
from common.trace import (
    TraceMiddleware,
    TraceWriter,
    _sanitize_attrs,
    configure_trace_writer,
    current_trace,
    current_trace_id,
    reset_trace_writer,
    trace_context,
    trace_headers,
    trace_span,
)
from orchestrator.trace_api import get_trace, list_session_traces


@pytest.fixture(autouse=True)
def _clean_writer(monkeypatch):
    settings = Settings(trace_enabled=True, trace_sample=1.0)
    # trace_span / trace_context 读取进程级 settings，测试里显式打开并固定采样。
    monkeypatch.setattr("common.trace.get_settings", lambda: settings)
    reset_trace_writer()
    yield
    reset_trace_writer()


def _writer(engine) -> TraceWriter:
    settings = Settings(trace_enabled=True, trace_sample=1.0)
    writer = TraceWriter(settings, engine=engine)
    configure_trace_writer(writer)
    return writer


def test_trace_context_reuses_trace_id():
    with trace_context(session_id="ses_1"):
        first = trace_headers()["x-trace-id"]
        with trace_context(request_id="job_1"):
            assert trace_headers()["x-trace-id"] == first
            assert current_trace()["request_id"] == "job_1"
        assert "request_id" not in current_trace()
    assert trace_headers() == {}


def test_sanitize_attrs_hides_payload_by_default():
    settings = Settings(trace_enabled=True)
    attrs = _sanitize_attrs({"system_prompt": "very secret", "model": "qwen", "stage": "created"}, settings)
    assert attrs["system_prompt_chars"] == len("very secret")
    assert "system_prompt" not in attrs
    assert attrs["model"] == "qwen"


async def test_trace_span_written_to_db(engine, session):
    writer = _writer(engine)
    with trace_context(service="orchestrator", session_id="ses_1"):
        async with trace_span("node.parse", kind="node", attrs={"stage": "created"}) as span:
            span.set_usage(model="qwen", prompt_tokens=7, completion_tokens=11)
    await writer.flush()

    rows = (await session.execute(select(TraceSpan))).scalars().all()
    assert len(rows) == 1
    row = rows[0]
    assert row.kind == "node"
    assert row.session_id == "ses_1"
    assert row.model == "qwen"
    assert row.prompt_tokens == 7
    assert row.completion_tokens == 11
    assert row.duration_ms >= 0


async def test_trace_span_records_error(engine, session):
    writer = _writer(engine)
    with pytest.raises(RuntimeError):
        async with trace_span("node.solve"):
            raise RuntimeError("boom")
    await writer.flush()

    row = (await session.execute(select(TraceSpan))).scalars().one()
    assert row.status == "error"
    assert row.error_code == "RuntimeError"


async def test_middleware_propagates_trace_id(engine, session):
    writer = _writer(engine)
    app = FastAPI()

    @app.get("/v1/sessions/{session_id}/ping")
    async def ping(session_id: str) -> dict:
        return {"trace": trace_headers().get("x-trace-id"), "session_id": session_id}

    app.add_middleware(TraceMiddleware, service="demo", settings=Settings(trace_enabled=True))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/v1/sessions/ses_9/ping", headers={"X-Trace-Id": "trace-abc"})

    assert resp.status_code == 200
    assert resp.headers["x-trace-id"] == "trace-abc"
    assert resp.json()["trace"] == "trace-abc"
    await writer.flush()

    row = (await session.execute(select(TraceSpan))).scalars().one()
    assert row.service == "demo"
    assert row.kind == "http"
    assert row.session_id == "ses_9"


async def test_trace_query_api(engine, session):
    writer = _writer(engine)
    with trace_context(service="orchestrator", session_id="ses_q"):
        trace_id = current_trace_id()
        async with trace_span("node.intake"):
            pass
    await writer.flush()

    detail = await get_trace(str(trace_id), session)
    assert detail["trace_id"] == trace_id
    assert len(detail["spans"]) == 1

    items = await list_session_traces("ses_q", session)
    assert items[0]["trace_id"] == trace_id
    assert items[0]["span_count"] == 1

    with pytest.raises(NotFoundError):
        await get_trace("missing", session)