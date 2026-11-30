import pytest

from workforce.assistant.loop import run_turn
from workforce.assistant.tools import ToolContext
from workforce.auth import Identity
from workforce.models import Team, TeamManager


class FakeGateway:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []
        self.data = []

    async def complete(self, purpose, data):
        self.calls.append(purpose)
        self.data.append(data)
        return {
            "output": self.outputs.pop(0),
            "model": "mock",
            "prompt_version": "v1",
            "latency_ms": 1,
        }


class RecordingGateway(FakeGateway):
    def __init__(self, outputs, session):
        super().__init__(outputs)
        self.session = session
        self.in_transactions: list[bool] = []

    async def complete(self, purpose, data):
        self.in_transactions.append(self.session.in_transaction())
        return await super().complete(purpose, data)


class FakeKb:
    async def search(self, queries, *, original_query, top_k=5):
        return {
            "hits": [
                {
                    "chunk_id": "a" * 16,
                    "content": "客诉由主管处理",
                    "source": "complaint.md",
                    "heading": "受理",
                    "score": 0.9,
                }
            ],
            "corpus_version": "v1",
        }


async def _seed(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    await session.commit()


async def test_tool_call_then_reply(session):
    await _seed(session)
    gateway = FakeGateway(
        [
            {"say": "", "tool_call": {"name": "team_members", "arguments": {"team_id": "t1"}}},
            {"say": "当前没有员工。", "tool_call": None},
        ]
    )
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await run_turn([{"role": "user", "content": "团队有哪些人？"}], ctx, gateway)
    assert result["reply"] == "当前没有员工。"
    assert result["tool_calls"][0]["name"] == "team_members"


async def test_turn_ends_read_transaction_before_next_llm_call(session):
    await _seed(session)
    gateway = RecordingGateway(
        [
            {"say": "", "tool_call": {"name": "team_members", "arguments": {"team_id": "t1"}}},
            {"say": "当前没有员工。", "tool_call": None},
        ],
        session,
    )
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await run_turn([{"role": "user", "content": "团队有哪些人？"}], ctx, gateway)
    assert result["tool_calls"][0]["name"] == "team_members"
    assert gateway.in_transactions == [False, False]


async def test_max_iterations_stops(session):
    await _seed(session)
    call = {"say": "", "tool_call": {"name": "team_members", "arguments": {"team_id": "t1"}}}
    gateway = FakeGateway([call] * 10)
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await run_turn([{"role": "user", "content": "循环"}], ctx, gateway)
    assert len(gateway.calls) == 4
    assert "缩小" in result["reply"]


async def test_citations_are_validated(session):
    await _seed(session)
    chunk = "a" * 16
    gateway = FakeGateway(
        [
            {"say": "", "tool_call": {"name": "search_sop", "arguments": {"queries": ["客诉"]}}},
            {"say": f"按制度处理 [{chunk}]，另见 [{'b' * 16}]。", "tool_call": None},
        ]
    )
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=FakeKb())
    result = await run_turn([{"role": "user", "content": "客诉怎么处理？"}], ctx, gateway)
    assert result["citations_valid"] is False
    assert [item["chunk_id"] for item in result["citations"]] == [chunk]


@pytest.mark.parametrize("prefix", ["", "chunk_id: ", "chunk_id：", "chunk id : "])
async def test_prefixed_chunk_id_citation_is_recognized(session, prefix):
    await _seed(session)
    chunk = "a" * 16
    gateway = FakeGateway(
        [
            {"say": "", "tool_call": {"name": "search_sop", "arguments": {"queries": ["客诉"]}}},
            {"say": f"按制度处理 [{prefix}{chunk}]。", "tool_call": None},
        ]
    )
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=FakeKb())
    result = await run_turn([{"role": "user", "content": "客诉怎么处理？"}], ctx, gateway)
    assert result["citations_valid"] is True
    assert [item["chunk_id"] for item in result["citations"]] == [chunk]


async def test_turn_passes_selected_team_context(session):
    gateway = FakeGateway([{"say": "好的", "tool_call": None}])
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    await run_turn(
        [{"role": "user", "content": "今天谁值班？"}],
        ctx,
        gateway,
        team_id="t1",
        team_name="A店",
    )
    assert gateway.data[0]["team_context"] == {"team_id": "t1", "team_name": "A店"}


async def test_prompt_budget_drops_oldest_and_keeps_last_user_message(session):
    gateway = FakeGateway([{"say": "好的", "tool_call": None}])
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    messages = [
        {"role": "user" if index % 2 == 0 else "assistant", "content": "x" * 1900}
        for index in range(20)
    ]
    messages[-1] = {"role": "user", "content": "最新问题" + "x" * (1900 - len("最新问题"))}
    await run_turn(messages, ctx, gateway)
    outgoing = gateway.data[0]["messages"]
    assert sum(len(message["content"]) for message in outgoing) <= 28000
    assert outgoing[-1] == messages[-1]
    assert len(outgoing) < len(messages)


async def test_result_contract_and_blank_reply_fallback(session):
    gateway = FakeGateway([{"say": "   ", "tool_call": None}])
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await run_turn([{"role": "user", "content": "你好"}], ctx, gateway)
    assert set(result) == {
        "reply",
        "tool_calls",
        "citations",
        "citations_valid",
        "model",
        "prompt_version",
        "latency_ms",
        "degraded",
    }
    assert result["latency_ms"] == 1
    assert result["reply"].strip() != ""
    assert result["citations_valid"] is True
    assert result["degraded"] is False
