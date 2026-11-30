"""隔离区原文与报告的读写；目录名只允许安全字符。"""

import json
import re
import shutil
from pathlib import Path

from common.config import get_settings
from common.errors import ValidationError

_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")


def _base(root: str | None = None) -> Path:
    return Path(root or get_settings().audit_isolated_dir)


def _safe_id(audit_id: str) -> str:
    if not isinstance(audit_id, str) or not _SAFE_ID.fullmatch(audit_id):
        raise ValidationError("审计编号非法")
    return audit_id


def write_isolated(audit_id: str, content: str, report: dict, *, root: str | None = None) -> str:
    target = _base(root) / _safe_id(audit_id)
    target.mkdir(parents=True, exist_ok=True)
    (target / "source.md").write_text(content, encoding="utf-8")
    (target / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return f"{audit_id}/source.md"


def read_isolated(audit_id: str, *, root: str | None = None) -> str | None:
    path = _base(root) / _safe_id(audit_id) / "source.md"
    return path.read_text(encoding="utf-8") if path.exists() else None


def delete_isolated(audit_id: str, *, root: str | None = None) -> None:
    target = _base(root) / _safe_id(audit_id)
    if target.exists():
        shutil.rmtree(target)