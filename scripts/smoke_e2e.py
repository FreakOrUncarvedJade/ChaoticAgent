"""端到端冒烟：会话 → 约束审核 → 求解 → 结果审核（带锁定）→ 发布。

前置：orchestrator(8000) / constraints(8001) / solver(8002) / data(8003) 已启动，
LLM 走 mock，不访问外网。Docker Compose 已延期，不参与本脚本验收。
"""

import sys
import time

import httpx

BASE = "http://localhost:8000"


def wait_gate(client: httpx.Client, session_id: str, gate: str, timeout_s: float = 120) -> dict:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        detail = client.get(f"{BASE}/v1/sessions/{session_id}").json()
        if detail.get("pending_gate") and detail["pending_gate"]["gate"] == gate:
            return detail
        if detail.get("status") in {"failed", "cancelled", "timeout"}:
            raise SystemExit(f"会话失败: {detail.get('error')}")
        time.sleep(1)
    raise SystemExit(f"等待 {gate} 超时")


def main() -> int:
    with httpx.Client(timeout=30) as client:
        created = client.post(
            f"{BASE}/v1/sessions",
            json={"requirement_text": "下周早班每班至少 3 人，夜班尽量平均", "template": "call_center"},
        ).json()
        session_id = created["session_id"]

        first = wait_gate(client, session_id, "constraints")
        assert first["pending_gate"]["validation"]["ok"] is True, first

        client.post(
            f"{BASE}/v1/sessions/{session_id}/reviews",
            json={"review_id": "smoke-r1", "gate": "constraints", "decision": "approve"},
        )

        second = wait_gate(client, session_id, "result")
        solution = second["pending_gate"]["solution"]
        assert solution["assignments"], "没有生成任何班次"
        assert not solution["violations"], f"硬约束违反: {solution['violations'][:3]}"

        locked = solution["assignments"][0]
        client.post(
            f"{BASE}/v1/sessions/{session_id}/reviews",
            json={
                "review_id": "smoke-r2",
                "gate": "result",
                "decision": "approve",
                "locks": [locked],
            },
        )

        for _ in range(120):
            detail = client.get(f"{BASE}/v1/sessions/{session_id}").json()
            if detail["status"] == "succeeded":
                break
            time.sleep(1)
        else:
            print("发布超时", file=sys.stderr)
            return 1

        assert detail["audit_versions"], "没有审计版本"
        published = detail.get("solution") or {}
        assert any(a == locked for a in published.get("assignments", [])), f"发布结果丢失锁定班次: {locked}"
        print(
            f"OK session={session_id} versions={len(detail['audit_versions'])} "
            f"assignments={len(solution['assignments'])}"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
