from ssa.common.errors import InfeasibleError, NotFoundError


def test_not_found_serializes_with_code_and_details():
    err = NotFoundError("会话不存在", details={"session_id": "s_1"})
    assert err.http_status == 404
    assert err.to_payload() == {
        "code": "not_found",
        "message": "会话不存在",
        "details": {"session_id": "s_1"},
    }


def test_infeasible_carries_conflict_indices():
    err = InfeasibleError("约束冲突", details={"conflict_indices": [1, 4]})
    assert err.http_status == 409
    assert err.to_payload()["details"]["conflict_indices"] == [1, 4]
