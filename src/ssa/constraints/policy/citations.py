from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.policy.retriever import search
from ssa.constraints.policy.store import load_clauses

QUERY_BY_TYPE = {
    "coverage": "每班在岗人数不得低于需求",
    "rest_between_shifts": "两个班次之间连续休息时间",
    "max_weekly_hours": "每周工作时间上限",
    "min_weekly_hours": "最低工作时间",
    "max_consecutive_days": "连续工作天数上限",
    "max_one_shift_per_day": "同一天不得安排两个班次",
    "skill_match": "岗位资质与培训",
    "fairness": "夜班周末班次均衡分配",
    "preference_satisfaction": "员工班次偏好",
    "required_day_off": "每周至少休息一日",
}


def attach_citations(problem: ScheduleProblem, top_k: int = 1) -> dict[int, list[str]]:
    citations: dict[int, list[str]] = {}
    for idx, c in enumerate(problem.constraints):
        if c.level != "hard":
            continue
        hits = search(QUERY_BY_TYPE.get(c.type, c.type), top_k=top_k, tags=[c.type])
        if hits:
            citations[idx] = [h["clause_id"] for h in hits]
    return citations


def verify_citations(problem: ScheduleProblem, citations: dict[int, list[str]]) -> dict:
    clauses = {c.clause_id: c for c in load_clauses()}
    valid: list[dict] = []
    invalid: list[dict] = []
    for idx_str, ids in citations.items():
        idx = int(idx_str)
        if not 0 <= idx < len(problem.constraints):
            invalid.append({"constraint_index": idx, "clause_id": None, "reason": "约束下标越界"})
            continue
        kind = problem.constraints[idx].type
        for clause_id in dict.fromkeys(ids):
            clause = clauses.get(clause_id)
            if clause is None:
                invalid.append({"constraint_index": idx, "clause_id": clause_id, "reason": "条款不存在"})
            elif kind not in clause.tags:
                invalid.append(
                    {"constraint_index": idx, "clause_id": clause_id, "reason": "条款与约束类型不匹配"}
                )
            else:
                valid.append({"constraint_index": idx, "clause_id": clause_id, "article": clause.article})
    total = len(valid) + len(invalid)
    return {"valid": valid, "invalid": invalid, "precision": round(len(valid) / total, 4) if total else 0.0}
