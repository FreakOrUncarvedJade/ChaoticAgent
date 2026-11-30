"""基线 Agent：关键词与正则走确定性规则，模型只辅助分类。"""

import logging
import re

from audit_service.agents.base import run_json
from audit_service.prompts import BASELINE_PROMPT, SYSTEM_PREFIX
from audit_service.schemas import BaselineCheck, BaselineOut, FindingRecord, Section
from common.audit_settings import AuditBaseline
from common.errors import LlmError
from common.llm import LlmClient

logger = logging.getLogger(__name__)


def mask_value(value: str) -> str:
    """敏感值只保留首 2 位与末 4 位，其余星号。"""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:2]}{'*' * (len(value) - 6)}{value[-4:]}"


# 与词边界无关的数字兜底：中文等非分隔字符紧邻时 \b 不命中，这里按形态长度直接脱敏。
_DIGIT_FALLBACK = re.compile(r"(?<!\d)(?:\d{17}[Xx]|\d{11,19})(?!\d)")


def _mask_sensitive_text(text: str, baseline: AuditBaseline) -> str:
    """把文本中命中基线敏感正则的值替换为脱敏形式，模型产出的敏感摘录也不得原文入库。"""
    masked = text
    for pattern in baseline.sensitive_patterns:
        masked = re.sub(pattern.regex, lambda match: mask_value(match.group(0)), masked)
    return _DIGIT_FALLBACK.sub(lambda match: mask_value(match.group(0)), masked)


def deterministic_checks(text: str, baseline: AuditBaseline) -> tuple[list[BaselineCheck], list[FindingRecord]]:
    checks: list[BaselineCheck] = []
    findings: list[FindingRecord] = []

    for element in baseline.required_elements:
        passed = element in text
        checks.append(
            BaselineCheck(rule_id=f"required:{element}", passed=passed, detail="已找到" if passed else "未找到")
        )

    for keyword in baseline.blacklist_keywords:
        if keyword in text:
            checks.append(BaselineCheck(rule_id=f"blacklist:{keyword}", passed=False, detail="命中黑名单", quote=keyword))
            findings.append(
                FindingRecord(
                    dimension="malicious",
                    severity="high",
                    quote=keyword,
                    reason=f"命中黑名单关键词：{keyword}",
                    confidence=100,
                    agent="baseline",
                    verified_status="confirmed",
                )
            )

    for topic in baseline.blocked_topics:
        if topic in text:
            checks.append(BaselineCheck(rule_id=f"blocked:{topic}", passed=False, detail="命中违禁主题", quote=topic))
            findings.append(
                FindingRecord(
                    dimension="malicious",
                    severity="high",
                    quote=topic,
                    reason=f"包含违禁主题：{topic}",
                    confidence=100,
                    agent="baseline",
                    verified_status="confirmed",
                )
            )

    seen: set[str] = set()
    for pattern in baseline.sensitive_patterns:
        match = re.search(pattern.regex, text)
        if not match:
            continue
        quote = mask_value(match.group(0))
        if quote in seen:
            continue
        seen.add(quote)
        checks.append(
            BaselineCheck(rule_id=f"sensitive:{pattern.name}", passed=False, detail="命中敏感信息", quote=quote)
        )
        findings.append(
            FindingRecord(
                dimension="sensitive",
                severity=pattern.severity,
                quote=quote,
                reason=f"检测到{pattern.name}",
                confidence=100,
                agent="baseline",
                verified_status="confirmed",
            )
        )
    return checks, findings


async def run_baseline(
    llm: LlmClient, *, text: str, sections: list[Section], baseline: AuditBaseline
) -> tuple[str, list[BaselineCheck], list[FindingRecord]]:
    checks, findings = deterministic_checks(text, baseline)
    user = f"可选分类：{'、'.join(baseline.doc_classes)}\n\n文档节选：\n{text[:1500]}"
    try:
        out = await run_json(llm, system=SYSTEM_PREFIX + BASELINE_PROMPT, user=user, schema=BaselineOut)
    except LlmError:
        # 模型分类失败不能把整单审计打成 failed：确定性规则已覆盖黑名单与敏感信息，
        # 分类回退“其他”，文档会落到无关/拒绝（均需人工复核），不会自动入库。
        logger.warning("baseline classification failed, fallback to deterministic checks")
        return "其他", checks, findings
    existing = {item.rule_id for item in checks}
    checks.extend(item for item in out.baseline_checks if item.rule_id not in existing)
    for item in out.findings:
        quote, reason = item.quote[:1000], item.reason[:1000]
        if item.dimension == "sensitive":
            quote = _mask_sensitive_text(quote, baseline)
            reason = _mask_sensitive_text(reason, baseline)
        findings.append(
            FindingRecord(
                dimension=item.dimension,
                severity=item.severity,
                quote=quote,
                reason=reason,
                confidence=item.confidence,
                agent="baseline",
                verified_status="pending",
            )
        )
    return out.doc_class.strip() or "其他", checks, findings
