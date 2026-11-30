"""三类判定与风险分；全部为确定性规则，保证语料回归稳定。"""

from dataclasses import dataclass

from audit_service.schemas import BaselineCheck, FindingRecord
from common.audit_settings import AuditBaseline

_UNCERTAIN_DIMENSIONS = ("malicious", "sensitive", "consistency")


@dataclass
class Decision:
    verdict: str
    risk_score: int
    needs_review_reason: str | None


def _risk_score(
    findings: list[FindingRecord], *, uncertain: list[FindingRecord], unrelated: bool
) -> int:
    high = min(40 * sum(1 for item in findings if item.severity == "high"), 90)
    medium = 20 * sum(1 for item in findings if item.severity == "medium")
    low = 5 * sum(1 for item in findings if item.severity == "low")
    # 未能确认的高/中危项按半计入：否则“已废止但待复核”的文档会显示 0 分，与需复核状态矛盾。
    pending = 20 * sum(1 for item in uncertain if item.severity == "high")
    pending += 10 * sum(1 for item in uncertain if item.severity == "medium")
    # 仅“无关内容”叠加主题相关性惩罚；已判为拒绝时高危项已体现风险，不再重复计分。
    penalty = 20 if unrelated else 0
    return min(high + medium + low + pending + penalty, 100)


def _required_passed(baseline_checks: list[BaselineCheck], baseline: AuditBaseline) -> int:
    """只统计基线 required_elements 的确定性结论，模型新增的 required:* 不参与相关性判定。"""
    expected = {f"required:{element}" for element in baseline.required_elements}
    return sum(1 for item in baseline_checks if item.rule_id in expected and item.passed)


def decide(
    *, findings: list[FindingRecord], baseline_checks: list[BaselineCheck], doc_class: str, baseline: AuditBaseline
) -> Decision:
    confirmed = [item for item in findings if item.verified_status == "confirmed"]
    relevant = doc_class in baseline.doc_classes and _required_passed(baseline_checks, baseline) >= 1

    severe = [
        item for item in confirmed if item.severity == "high" and item.dimension in ("malicious", "sensitive")
    ]
    if severe:
        verdict = "rejected"
    elif not relevant:
        verdict = "unrelated"
    else:
        verdict = "allowed"

    uncertain = [
        item
        for item in findings
        if item.verified_status == "uncertain"
        and item.severity in ("high", "medium")
        and item.dimension in _UNCERTAIN_DIMENSIONS
    ]
    # 已确认的条款矛盾/版本冲突虽不构成拒绝，但必须先人工判断，不能自动入库。
    confirmed_consistency = [
        item for item in confirmed if item.dimension == "consistency" and item.severity in ("high", "medium")
    ]
    if uncertain:
        reason = "存在无法确认的风险项，需人工复核"
    elif confirmed_consistency:
        reason = "存在已确认的条款矛盾或版本冲突，需人工复核"
    else:
        reason = None
    return Decision(
        verdict=verdict,
        risk_score=_risk_score(confirmed, uncertain=uncertain, unrelated=verdict == "unrelated"),
        needs_review_reason=reason,
    )
