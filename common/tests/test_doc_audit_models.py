from common.models import DocAudit, DocAuditFinding


async def test_doc_audit_defaults_and_relation(session):
    audit = DocAudit(
        id="aud_1",
        scope="admin",
        name="leave-policy.md",
        content_hash="a" * 64,
        content="# 请假制度\n\n## 发布部门\n\n人力资源部",
    )
    session.add(audit)
    await session.flush()

    finding = DocAuditFinding(
        id="fnd_1",
        audit_id=audit.id,
        dimension="sensitive",
        severity="high",
        quote="1101**********1234",
        reason="包含身份证号",
    )
    session.add(finding)
    await session.commit()

    assert audit.status == "pending"
    assert audit.stage == "pending"
    assert audit.token_usage == 0
    assert audit.budget_exceeded is False
    assert finding.verified_status == "pending"