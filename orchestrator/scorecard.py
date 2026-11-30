"""排班结果质量评分卡：把求解结果折算成可解释的分数与等级。

只依赖求解结果本身（assignments + metrics + violations），因此对“待审核”结果
和已发布结果都适用，不要求额外传入完整排班问题。
"""

from common.metrics import gini

_GRADE_THRESHOLDS = ((90, "A"), (80, "B"), (70, "C"))


def _grade(score: int) -> str:
    for threshold, label in _GRADE_THRESHOLDS:
        if score >= threshold:
            return label
    return "D"


def _coverage_shortfall(violations: list[dict]) -> int:
    total = 0
    for item in violations:
        if item.get("constraint_type") != "coverage":
            continue
        details = item.get("details") or {}
        total += max(0, int(details.get("demand", 0)) - int(details.get("assigned", 0)))
    return total


def build_scorecard(solution: dict) -> dict:
    """返回评分卡：总分（0-100）、等级、分项得分与关键指标。

    权重：覆盖 50%、硬约束 20%、公平性 30%。成本无法脱离预算单独判优，只作为指标展示。
    没有任何排班时整体记 0 分，避免“空结果满分”。
    """
    metrics = solution.get("metrics") or {}
    violations = solution.get("violations") or []
    assignments = solution.get("assignments") or []

    shortfall = _coverage_shortfall(violations)
    hard_violations = len(violations)
    hours_by_employee = metrics.get("hours_by_employee") or {}
    night_counts = metrics.get("night_counts") or {}
    gini_hours = gini([float(value) for value in hours_by_employee.values()])
    gini_night = gini([float(value) for value in night_counts.values()])

    if assignments:
        coverage_score = max(0, 100 - 20 * shortfall)
        hard_score = max(0, 100 - 10 * hard_violations)
        fairness_score = round(100 * (1 - max(gini_hours, gini_night)))
        overall = round(0.5 * coverage_score + 0.2 * hard_score + 0.3 * fairness_score)
    else:
        coverage_score = hard_score = fairness_score = overall = 0

    return {
        "status": solution.get("status", ""),
        "overall": overall,
        "grade": _grade(overall),
        "review_required": shortfall > 0 or hard_violations > 0,
        "items": {
            "coverage": {
                "label": "班次覆盖",
                "score": coverage_score,
                "value": shortfall,
                "detail": f"缺口 {shortfall} 人次" if shortfall else "无缺口",
            },
            "hard_constraints": {
                "label": "硬约束",
                "score": hard_score,
                "value": hard_violations,
                "detail": f"{hard_violations} 条违规" if hard_violations else "全部满足",
            },
            "fairness": {
                "label": "公平性",
                "score": fairness_score,
                "value": max(gini_hours, gini_night),
                "detail": f"工时基尼 {gini_hours:.3f} / 夜班基尼 {gini_night:.3f}",
            },
        },
        "metrics": {
            "cost": metrics.get("cost", 0),
            "total_hours": metrics.get("total_hours", 0),
            "coverage_shortfall": shortfall,
            "hard_violations": hard_violations,
            "gini_hours": gini_hours,
            "gini_night": gini_night,
            "night_shifts": sum(int(value) for value in night_counts.values()),
            "weekend_shifts": sum(
                int(value) for value in (metrics.get("weekend_counts") or {}).values()
            ),
        },
    }