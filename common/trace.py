"""调用链追踪：ContextVar 保存链路上下文，后台异步队列批量写入 trace_spans。

参照 AllFusion-public 的 trace_sink / tracer 设计，把存储从 ClickHouse 平移到现有 PostgreSQL：
- 入口中间件为每个 HTTP 请求生成 trace_id，并在响应头回写 X-Trace-Id；
- 跨服务调用透传 X-Trace-Id，把同一业务链路的 span 串到同一个 trace_id；
- 编排节点与 LLM 调用通过 trace_span 生成子 span；
- 写入走有界队列与后台任务，队列满时丢弃最旧数据，绝不阻塞主流程。
"""

import asyncio
import hashlib
import json
import logging
import random
import re
import secrets
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send

from common.config import Settings, get_settings
from common.db import make_engine

logger = logging.getLogger(__name__)

TRACE_HEADER = "x-trace-id"
_SKIP_PATHS = {"/healthz", "/metrics", "/favicon.ico"}
_SESSION_PATH = re.compile(r"/v1/(?:internal/)?sessions/([A-Za-z0-9_-]+)")
_COOKIE_NAME = "ssa_session"
# 命中这些键的正文默认只记长度，避免 prompt / 回答等敏感内容落库。
_SENSITIVE_HINTS = ("prompt", "system", "user", "content", "answer", "question", "document", "text")

_context: ContextVar[dict[str, Any] | None] = ContextVar("ssa_trace_context", default=None)

_writer: "TraceWriter | None" = None


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def current_trace() -> dict[str, Any]:
    return _context.get() or {}


def current_trace_id() -> str | None:
    return (_context.get() or {}).get("trace_id")


def trace_headers() -> dict[str, str]:
    """跨服务调用时透传链路 ID；没有上下文时返回空字典，调用方可直接展开。"""
    trace_id = current_trace_id()
    return {TRACE_HEADER: trace_id} if trace_id else {}


def _clamp_sample(value: float) -> float:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return 1.0


def _is_sampled(settings: Settings) -> bool:
    return random.random() < _clamp_sample(settings.trace_sample)


@contextmanager
def trace_context(**fields: Any) -> Iterator[dict[str, Any]]:
    """绑定/补充链路上下文；已有 trace 时沿用原 trace_id 与采样结果。"""
    settings = get_settings()
    ctx = dict(_context.get() or {})
    if not ctx.get("trace_id"):
        ctx["trace_id"] = new_trace_id()
    if "sampled" not in ctx:
        ctx["sampled"] = _is_sampled(settings)
    ctx.update({key: value for key, value in fields.items() if value is not None})
    token = _context.set(ctx)
    try:
        yield ctx
    finally:
        _context.reset(token)


def _clip_text(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit] + "...(truncated)"


def _sanitize_attrs(attrs: dict[str, Any] | None, settings: Settings) -> dict[str, Any]:
    if not attrs:
        return {}
    limit = max(200, settings.trace_max_attrs_chars)
    result: dict[str, Any] = {}
    for key, value in attrs.items():
        lowered = key.lower()
        if not settings.trace_store_payload and any(hint in lowered for hint in _SENSITIVE_HINTS):
            result[f"{key}_chars"] = len(value) if isinstance(value, (str, list, dict)) else 0
            continue
        if isinstance(value, str):
            result[key] = _clip_text(value, limit)
        elif isinstance(value, (int, float, bool)) or value is None:
            result[key] = value
        else:
            result[key] = _clip_text(json.dumps(value, ensure_ascii=False, default=str), limit)
    encoded = json.dumps(result, ensure_ascii=False, default=str)
    if len(encoded) > limit:
        return {"truncated": True, "chars": len(encoded)}
    return result


class SpanHandle:
    """供调用方补充 model / token / 业务属性，退出时统一落库。"""

    def __init__(self) -> None:
        self.model: str | None = None
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.attrs: dict[str, Any] = {}

    def set_usage(
        self,
        *,
        model: str | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        if model:
            self.model = model
        self.prompt_tokens = max(0, int(prompt_tokens or 0))
        self.completion_tokens = max(0, int(completion_tokens or 0))

    def set_attrs(self, values: dict[str, Any]) -> None:
        self.attrs.update(values)


class TraceWriter:
    """有界队列 + 后台批量写入；写失败只记录日志，不影响业务。"""

    def __init__(self, settings: Settings, engine=None) -> None:
        self.settings = settings
        self.engine = engine or make_engine(settings.database_url)
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=max(1, settings.trace_queue_max))
        self._task: asyncio.Task | None = None
        self._schema_ready = False
        self._failed = 0

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        if self._task is None:
            self._task = loop.create_task(self._run())

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def offer(self, row: dict[str, Any]) -> None:
        try:
            self.queue.put_nowait(row)
        except asyncio.QueueFull:
            # 队列满时丢弃最旧数据，保证新链路仍可观测且不阻塞业务。
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self.queue.put_nowait(row)
            except asyncio.QueueFull:
                pass

    async def _run(self) -> None:
        while True:
            first = await self.queue.get()
            batch = [first]
            while len(batch) < max(1, self.settings.trace_batch_size):
                try:
                    batch.append(self.queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            await self._write(batch)

    async def flush(self) -> None:
        """仅用于测试与优雅退出：把当前队列一次性写完。"""
        while True:
            batch: list[dict[str, Any]] = []
            while len(batch) < max(1, self.settings.trace_batch_size):
                try:
                    batch.append(self.queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            if not batch:
                return
            await self._write(batch)

    async def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        from common.models import TraceSpan

        async with self.engine.begin() as conn:
            await conn.run_sync(lambda sync_conn: TraceSpan.__table__.create(sync_conn, checkfirst=True))
        self._schema_ready = True

    async def _write(self, batch: list[dict[str, Any]]) -> None:
        try:
            await self._ensure_schema()
            from common.models import TraceSpan

            async with self.engine.begin() as conn:
                await conn.execute(TraceSpan.__table__.insert(), batch)
        except Exception:  # trace 失败不能影响业务
            self._failed += 1
            if self._failed == 1 or self._failed % 100 == 0:
                logger.warning("trace 写入失败（累计 %s 批）", self._failed, exc_info=True)


def get_writer() -> TraceWriter | None:
    global _writer
    if _writer is not None:
        return _writer
    settings = get_settings()
    if not settings.trace_enabled:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    _writer = TraceWriter(settings)
    _writer.start(loop)
    return _writer


def configure_trace_writer(writer: TraceWriter | None) -> None:
    """测试注入 writer；传 None 等价于重置。"""
    global _writer
    if _writer is not None and _writer is not writer:
        _writer.stop()
    _writer = writer


def reset_trace_writer() -> None:
    configure_trace_writer(None)


def _emit(row: dict[str, Any]) -> None:
    writer = get_writer()
    if writer is not None:
        writer.offer(row)


@asynccontextmanager
async def trace_span(
    node: str,
    kind: str = "node",
    *,
    attrs: dict[str, Any] | None = None,
    model: str | None = None,
    service: str | None = None,
) -> AsyncIterator[SpanHandle]:
    """生成一个子 span；异常会标记 status 并在退出后照常抛出。"""
    settings = get_settings()
    parent_ctx = _context.get() or {}
    trace_id = parent_ctx.get("trace_id") or new_trace_id()
    sampled = parent_ctx.get("sampled")
    if sampled is None:
        sampled = _is_sampled(settings)
    span_id = new_span_id()
    parent_span_id = parent_ctx.get("parent_span_id")
    ctx = {**parent_ctx, "trace_id": trace_id, "sampled": sampled, "parent_span_id": span_id}
    if service:
        ctx["service"] = service
    token = _context.set(ctx)
    started = time.perf_counter()
    handle = SpanHandle()
    status = "ok"
    error_code: str | None = None
    try:
        yield handle
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    except Exception as exc:  # 需要记录任意异常后再抛出
        if "Interrupt" in type(exc).__name__:
            status = "interrupted"
        else:
            status = "error"
            error_code = type(exc).__name__
        raise
    finally:
        _context.reset(token)
        if settings.trace_enabled and sampled:
            _emit(
                {
                    "ts": datetime.now(UTC),
                    "trace_id": trace_id,
                    "span_id": span_id,
                    "parent_span_id": parent_span_id,
                    "service": service or ctx.get("service") or "",
                    "node": node,
                    "kind": kind,
                    "status": status,
                    "error_code": error_code,
                    "model": handle.model or model,
                    "prompt_tokens": handle.prompt_tokens,
                    "completion_tokens": handle.completion_tokens,
                    "duration_ms": max(0, int((time.perf_counter() - started) * 1000)),
                    "session_id": ctx.get("session_id"),
                    "thread_id": ctx.get("thread_id"),
                    "request_id": ctx.get("request_id"),
                    "user_hash": ctx.get("user_hash"),
                    "attrs": _sanitize_attrs({**(attrs or {}), **handle.attrs}, settings),
                }
            )


def _session_from_path(path: str) -> str | None:
    match = _SESSION_PATH.search(path)
    return match.group(1) if match else None


def _user_hash(headers: dict[str, str]) -> str | None:
    cookie = headers.get("cookie", "")
    match = re.search(rf"{_COOKIE_NAME}=([^;]+)", cookie)
    return hashlib.sha256(match.group(1).encode()).hexdigest()[:32] if match else None


class TraceMiddleware:
    """纯 ASGI 中间件：记录 HTTP span，不缓冲响应，兼容 SSE 流式输出。"""

    def __init__(self, app: ASGIApp, service: str = "service", settings: Settings | None = None) -> None:
        self.app = app
        self.service = service
        self.settings = settings or get_settings()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.settings.trace_enabled:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path in _SKIP_PATHS:
            await self.app(scope, receive, send)
            return

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope.get("headers", [])
        }
        trace_id = headers.get(TRACE_HEADER) or new_trace_id()
        sampled = _is_sampled(self.settings)
        span_id = new_span_id()
        started = time.perf_counter()
        status_code = 500
        error_code: str | None = None
        ctx = {
            "trace_id": trace_id,
            "sampled": sampled,
            "parent_span_id": span_id,
            "service": self.service,
            "session_id": _session_from_path(path),
            "user_hash": _user_hash(headers),
        }
        token = _context.set(ctx)

        async def send_wrapper(message: dict) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                raw_headers = list(message.get("headers", []))
                if not any(name.lower() == TRACE_HEADER.encode() for name, _ in raw_headers):
                    raw_headers.append((TRACE_HEADER.encode(), trace_id.encode()))
                message = {**message, "headers": raw_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:  # 记录后继续抛出，由上层 500 处理
            error_code = type(exc).__name__
            raise
        finally:
            _context.reset(token)
            if sampled:
                _emit(
                    {
                        "ts": datetime.now(UTC),
                        "trace_id": trace_id,
                        "span_id": span_id,
                        "parent_span_id": None,
                        "service": self.service,
                        "node": f"http.{scope.get('method', '')} {path}",
                        "kind": "http",
                        "status": "ok" if status_code < 500 else "error",
                        "error_code": error_code,
                        "model": None,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "duration_ms": max(0, int((time.perf_counter() - started) * 1000)),
                        "session_id": ctx.get("session_id"),
                        "thread_id": None,
                        "request_id": None,
                        "user_hash": ctx.get("user_hash"),
                        "attrs": _sanitize_attrs(
                            {"method": scope.get("method", ""), "path": path, "status": status_code},
                            self.settings,
                        ),
                    }
                )