"""把 report_json 确定性渲染为 Markdown，不调用 LLM。"""

_VERDICTS = {"allowed": "允许纳入", "unrelated": "无关内容", "rejected": "应当拒绝"}


def _esc(value: object) -> str:
    text = str(value if value is not None else "")
    return text.replace("|", "\\|").replace("`", "\\`").replace("\n", " ")


def render_markdown(report: dict) -> str:
    verdict = report.get("verdict")
    lines = [
        f"# 文档审计报告：{report.get('doc_name', '')}",
        "",
        f"- 审计编号：{report.get('audit_id', '')}",
        f"- 结论：{_VERDICTS.get(verdict, '待人工复核')}",
        f"- 风险分：{report.get('risk_score', 0)}",
        f"- 基线版本：v{report.get('baseline_version', 1)}",
        "",
        "## 审计结论",
        "",
        report.get("summary") or "（暂无摘要）",
        "",
        "## 风险概览",
        "",
        "| 维度 | 分数 |",
        "| --- | --- |",
    ]
    scores = report.get("dimension_scores") or {}
    for dimension in ("relevance", "malicious", "sensitive", "consistency"):
        lines.append(f"| {dimension} | {_esc(scores.get(dimension, 0))} |")
    lines += ["", "## 风险明细", ""]
    findings = report.get("findings") or []
    if not findings:
        lines.append("未发现风险项。")
    else:
        lines += ["| 维度 | 级别 | 摘录 | 校验 |", "| --- | --- | --- | --- |"]
        for item in findings:
            lines.append(
                "| {d} | {s} | {q} | {v} |".format(
                    d=_esc(item.get("dimension")),
                    s=_esc(item.get("severity")),
                    q=_esc(item.get("quote")),
                    v=_esc(item.get("verification")),
                )
            )
    lines += ["", "## 基线检查", ""]
    checks = report.get("baseline_checks") or []
    if not checks:
        lines.append("无基线规则命中。")
    else:
        lines += ["| 规则 | 结果 | 说明 |", "| --- | --- | --- |"]
        for item in checks:
            lines.append(
                "| {r} | {p} | {d} |".format(
                    r=_esc(item.get("rule_id")),
                    p="通过" if item.get("passed") else "不通过",
                    d=_esc(item.get("detail")),
                )
            )
    lines += ["", "## 依据条款", ""]
    evidence = report.get("evidence") or []
    if not evidence:
        lines.append("未检索到依据条款。")
    for item in evidence:
        lines.append(f"- `{_esc(item.get('source'))}`：{_esc(item.get('snippet'))}")
    lines += ["", "## 复核建议", "", report.get("review_hint") or "无"]
    log = report.get("review_log") or []
    if log:
        lines += ["", "复核记录："]
        for item in log:
            lines.append(
                "- {at} {by} {action} {comment}".format(
                    at=item.get("at", ""),
                    by=item.get("by", ""),
                    action=item.get("action", ""),
                    comment=item.get("comment", ""),
                )
            )
    return "\n".join(lines) + "\n"