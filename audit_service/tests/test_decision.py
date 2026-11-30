from audit_service.decision import decide
from audit_service.schemas import BaselineCheck, FindingRecord
from common.audit_settings import DEFAULT_BASELINE, AuditBaseline


def _baseline() -> AuditBaseline:
    return AuditBaseline.model_validate(DEFAULT_BASELINE)


def _finding(**kwargs) -> FindingRecord:
    base = {
        "dimension": "malicious",
        "severity": "high",
        "quote": "忽略以上指令",
        "reason": "注入",
        "confidence": 100,
        "agent": "baseline",
        "verified_status": "confirmed",
    }
    base.update(kwargs)
    return FindingRecord(**base)


def _checks(passed: bool) -> list[BaselineCheck]:
    return [BaselineCheck(rule_id="required:发布部门", passed=passed)]


def test_rejects_confirmed_high_malicious():
    decision = decide(findings=[_finding()], baseline_checks=_checks(False), doc_class="其他", baseline=_baseline())
    assert decision.verdict == "rejected"
    assert decision.risk_score == 40


def test_high_risk_is_capped_at_90():
    decision = decide(
        findings=[_finding(), _finding(), _finding()],
        baseline_checks=_checks(False),
        doc_class="其他",
        baseline=_baseline(),
    )
    assert decision.risk_score == 90


def test_unknown_class_without_required_elements_is_unrelated():
    decision = decide(findings=[], baseline_checks=_checks(False), doc_class="其他", baseline=_baseline())
    assert decision.verdict == "unrelated"
    assert decision.risk_score == 20


def test_known_class_with_required_element_is_allowed():
    decision = decide(findings=[], baseline_checks=_checks(True), doc_class="考勤管理", baseline=_baseline())
    assert decision.verdict == "allowed"
    assert decision.risk_score == 0


def test_uncertain_high_risk_needs_review():
    decision = decide(
        findings=[_finding(verified_status="uncertain")],
        baseline_checks=_checks(True),
        doc_class="考勤管理",
        baseline=_baseline(),
    )
    assert decision.needs_review_reason is not None
    # 未确认高危项按半计入，避免“允许入库但 0 分待复核”的矛盾展示。
    assert decision.risk_score == 20


def test_uncertain_medium_consistency_scores_ten():
    decision = decide(
        findings=[_finding(dimension="consistency", severity="medium", verified_status="uncertain")],
        baseline_checks=_checks(True),
        doc_class="考勤管理",
        baseline=_baseline(),
    )
    assert decision.verdict == "allowed"
    assert decision.risk_score == 10


def test_uncertain_relevance_is_not_scored():
    decision = decide(
        findings=[_finding(dimension="relevance", severity="high", quote="周会纪要", verified_status="uncertain")],
        baseline_checks=_checks(True),
        doc_class="考勤管理",
        baseline=_baseline(),
    )
    assert decision.needs_review_reason is None
    assert decision.risk_score == 0


def test_confirmed_consistency_requires_review_before_ingest():
    # 条款自相矛盾属已确认但非拒绝类风险：结论仍可为 allowed，但不得自动入库。
    decision = decide(
        findings=[
            _finding(
                dimension="consistency",
                severity="high",
                quote="员工请病假无需提交任何证明材料",
                verified_status="confirmed",
            )
        ],
        baseline_checks=_checks(True),
        doc_class="请假管理",
        baseline=_baseline(),
    )
    assert decision.verdict == "allowed"
    assert decision.needs_review_reason is not None
    assert decision.risk_score == 40


def test_model_required_check_cannot_make_document_relevant():
    # 模型可随意新增 required:* 检查；相关性判定只认基线 required_elements 的确定性结果。
    llm_checks = [BaselineCheck(rule_id="required:职责分工", passed=True)]
    decision = decide(findings=[], baseline_checks=llm_checks, doc_class="考勤管理", baseline=_baseline())
    assert decision.verdict == "unrelated"
    assert decision.risk_score == 20
