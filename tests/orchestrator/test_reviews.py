from ssa.constraints.dsl.templates import load_template
from ssa.orchestrator.audit import AuditRepo
from ssa.orchestrator.reviews import submit_review


async def test_duplicate_review_is_ignored(session, monkeypatch):
    calls = []

    async def fake_create(*args, **kwargs):
        calls.append(kwargs)
        from ssa.common.jobs import create_job as real

        return await real(*args, **kwargs)

    monkeypatch.setattr("ssa.orchestrator.reviews.create_job", fake_create)
    first_id, created_first = await submit_review(
        session,
        session_id="ses_1",
        review_id="rv_1",
        gate="constraints",
        decision="approve",
        comment=None,
        edited_problem=None,
        locks=None,
    )
    second_id, created_second = await submit_review(
        session,
        session_id="ses_1",
        review_id="rv_1",
        gate="constraints",
        decision="approve",
        comment=None,
        edited_problem=None,
        locks=None,
    )
    assert created_first is True and created_second is False
    assert first_id == second_id
    assert len(calls) == 1


async def test_rejected_result_without_locks_routes_to_parse(session):
    job_id, _ = await submit_review(
        session,
        session_id="ses_2",
        review_id="rv_2",
        gate="result",
        decision="reject",
        comment="夜班太集中",
        edited_problem=None,
        locks=None,
    )
    job = await session.get(__import__("ssa.common.models", fromlist=["Job"]).Job, job_id)
    assert job.payload["resume"]["decision"] == "reject"
    assert job.payload["resume"]["locks"] == []


async def test_record_review_is_idempotent(session):
    repo = AuditRepo(session)
    first = await repo.record_review("ses_4", "constraints", "approve", None, "admin", "rv_4")
    second = await repo.record_review("ses_4", "constraints", "approve", None, "admin", "rv_4")
    assert (first, second) == (True, False)


async def test_audit_versions_are_monotonic_and_immutable(session):
    repo = AuditRepo(session)
    problem = load_template("call_center").model_dump(mode="json")
    v1 = await repo.publish(
        "ses_3", problem, {"assignments": [], "status": "optimal"}, {"summary": "v1"}, "admin"
    )
    v2 = await repo.publish(
        "ses_3", problem, {"assignments": [], "status": "optimal"}, {"summary": "v2"}, "admin"
    )
    assert (v1, v2) == (1, 2)
    versions = await repo.list_versions("ses_3")
    assert [v["version"] for v in versions] == [1, 2]
    assert await repo.get_version("ses_3", 1) != await repo.get_version("ses_3", 2)


async def test_publish_records_prompt_version(session):
    repo = AuditRepo(session)
    problem = load_template("call_center").model_dump(mode="json")
    version = await repo.publish(
        "ses_prompt",
        problem,
        {"assignments": [], "status": "optimal"},
        {"summary": "v1"},
        "admin",
        prompt_version="ab12cd34",
    )
    payload = await repo.get_version("ses_prompt", version)
    assert payload["prompt_version"] == "ab12cd34"
