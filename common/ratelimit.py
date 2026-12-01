"""进程内滑动窗口限流；单实例部署足够，多实例需换成共享存储。"""

import time
from collections import defaultdict, deque

from common.errors import SsaError
from common.logging import log_security_event


class RateLimitExceeded(SsaError):
    code, http_status = "rate_limited", 429


class SlidingWindowLimiter:
    def __init__(self, name: str, limit: int, window_s: float) -> None:
        self.name = name
        self.limit = limit
        self.window_s = window_s
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.monotonic()
        hits = self._hits[key]
        while hits and now - hits[0] >= self.window_s:
            hits.popleft()
        if len(hits) >= self.limit:
            log_security_event("rate_limited", limiter=self.name, subject=key)
            raise RateLimitExceeded("请求过于频繁，请稍后再试", details={"limiter": self.name})
        hits.append(now)

    def reset(self) -> None:
        self._hits.clear()


rag_question_limiter = SlidingWindowLimiter("rag_question", 30, 60.0)
kb_upload_limiter = SlidingWindowLimiter("kb_upload", 60, 60.0)


def reset_rate_limits() -> None:
    rag_question_limiter.reset()
    kb_upload_limiter.reset()