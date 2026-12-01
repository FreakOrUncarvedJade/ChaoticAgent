import logging

_security_logger = logging.getLogger("ssa.security")


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


def log_security_event(event: str, **fields: object) -> None:
    """安全事件结构化日志；调用方只传非敏感字段（用户名、限流器名、原因码）。"""
    detail = " ".join(
        f"{key}={value}" for key, value in sorted(fields.items()) if value is not None
    )
    _security_logger.warning("security_event=%s %s", event, detail)
