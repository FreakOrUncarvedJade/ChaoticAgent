import json

import pytest

from common.jobs import claim_job, create_job, finish_job, set_progress
from common.models import ScheduleSession
from orchestrator import service
from orchestrator.session_events import list_session_events, record_session_event
from orchestrator.worker import _save_session


class _Request:
    async def is_disconnected(self) -> bool:
        return False


async def _collect(stream) -> list[str]:
    return [chunk async for chunk in stream]


async def _prepare(session) -> str:
    session.add(ScheduleSession(id="ses_evt", requirement_text="x", base_problem={}))
    job, _created = await create_job(
        session, kind="orchestrate", payload={"session_id": "ses_evt"}, session_id="ses_evt"
    )
    record = await session.get(ScheduleSession, "ses_evt", populate_existing=True)
    record.latest_job_id = job.id
    await session.commit()
    return job.id


async def _drive_transitions(session, job_id: str) -> None:
    """模拟一次编排：所有状态变化都发生在同一个轮询窗口内。"""
    await record_session_event(session, "ses_evt")
    await claim_job(session, job_id)
    await record_session_event(session, "ses_evt")
    await set_progress(session, job_id, 40, "求解中")
    await record_session_event(session, "ses_evt")
    await finish_job(session, job_id, {"status": "published"})
    await record_session_event(session, "ses_evt")


@pytest.fixture
def stream_db(session, monkeypatch):
    async def fake_get_session():
        yield session

    monkeypatch.setattr(service, "get_session", fake_get_session)


async def test_stream_replays_every_transition_in_order(session, stream_db):
    job_id = await _prepare(session)
    await _drive_transitions(session, job_id)

    chunks = await _collect(service._event_stream("ses_evt", _Request()))
    events = [chunk for chunk in chunks if chunk.startswith("id: ")]
    payloads = [json.loads(chunk.split("data: ", 1)[1].strip()) for chunk in events]
    assert [(p["status"], p["progress"]) for p in payloads] == [
        ("pending", 0),
        ("running", 0),
        ("running", 40),
        ("succeeded", 100),
    ]
    ids = [int(chunk.split("\n", 1)[0].removeprefix("id: ")) for chunk in events]
    assert ids == sorted(ids)
    # 事件已覆盖全部变化，不应再补发无 id 的快照。
    assert not [chunk for chunk in chunks if chunk.startswith("data: ")]


async def test_stream_resumes_after_last_event_id(session, stream_db):
    job_id = await _prepare(session)
    await _drive_transitions(session, job_id)
    recorded = await list_session_events(session, "ses_evt")

    chunks = await _collect(service._event_stream("ses_evt", _Request(), recorded[1]["id"]))
    ids = [
        int(chunk.split("\n", 1)[0].removeprefix("id: "))
        for chunk in chunks
        if chunk.startswith("id: ")
    ]
    assert ids == [event["id"] for event in recorded[2:]]


async def test_stream_falls_back_to_snapshot_for_legacy_session(session, stream_db):
    job_id = await _prepare(session)
    await finish_job(session, job_id, {"status": "published"})

    chunks = await _collect(service._event_stream("ses_evt", _Request()))
    assert len(chunks) == 1
    payload = json.loads(chunks[0].removeprefix("data: ").strip())
    assert payload["status"] == "succeeded"
    assert payload["progress"] == 100


async def test_save_session_records_stage_event(session):
    session.add(ScheduleSession(id="ses_gate", requirement_text="x", base_problem={}))
    job, _created = await create_job(
        session, kind="orchestrate", payload={"session_id": "ses_gate"}, session_id="ses_gate"
    )
    record = await session.get(ScheduleSession, "ses_gate", populate_existing=True)
    record.latest_job_id = job.id
    await session.commit()

    await _save_session(
        session, "ses_gate", stage="awaiting_review", job_id=job.id, gate={"gate": "constraints"}
    )

    events = await list_session_events(session, "ses_gate")
    assert len(events) == 1
    assert events[0]["stage"] == "awaiting_review"
    assert events[0]["status"] == "pending"


async def test_record_session_event_skips_duplicates(session):
    await _prepare(session)
    await record_session_event(session, "ses_evt")
    await record_session_event(session, "ses_evt")
    assert len(await list_session_events(session, "ses_evt")) == 1