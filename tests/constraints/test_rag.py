from ssa.constraints.dsl.templates import load_template
from ssa.constraints.policy.citations import attach_citations, verify_citations
from ssa.constraints.policy.retriever import search
from ssa.constraints.policy.store import load_clauses
from ssa.evalsvc.ablation import run_rag_ablation
from ssa.evalsvc.scenarios import ScenarioSpec


def test_clause_library_has_tags_and_required_articles():
    clauses = load_clauses()
    assert len(clauses) >= 8
    ids = {c.clause_id for c in clauses}
    assert {"labor-36", "labor-38", "labor-41"} <= ids
    assert all(c.tags for c in clauses)


def test_search_finds_rest_clause():
    hits = search("连续工作后需要休息多久", top_k=3, tags=["rest_between_shifts"])
    assert hits and any("休息" in h["text"] for h in hits)


def test_attach_citations_only_for_hard_constraints():
    problem = load_template("call_center")
    citations = attach_citations(problem)
    assert citations
    for idx, clause_ids in citations.items():
        assert problem.constraints[idx].level == "hard"
        assert clause_ids


def test_verify_citations_detects_wrong_tag():
    problem = load_template("call_center")
    citations = attach_citations(problem)
    bad = {idx: ["clause-not-exists"] for idx in list(citations)[:1]}
    report = verify_citations(problem, bad)
    assert report["precision"] == 0.0
    assert report["invalid"]

    good = verify_citations(problem, citations)
    assert good["precision"] == 1.0

    # coverage 约束配上休息条款：必须被判定为类型不匹配
    coverage_idx = next(i for i, c in enumerate(problem.constraints) if c.type == "coverage")
    mismatch = verify_citations(problem, {coverage_idx: ["policy-3-1"]})
    assert mismatch["precision"] == 0.0
    assert mismatch["invalid"][0]["reason"] == "条款与约束类型不匹配"
    assert verify_citations(problem, {})["precision"] == 0.0


def test_rag_ablation_reports_citation_precision():
    specs = [
        ScenarioSpec(
            scenario_id="s1", template="call_center", size=20, seed=7, feasible=True, conflict=None
        )
    ]
    rows = run_rag_ablation(specs)
    assert {r["variant"] for r in rows} == {"rag_off", "rag_on"}
    off = next(r for r in rows if r["variant"] == "rag_off")
    on = next(r for r in rows if r["variant"] == "rag_on")
    # RAG 不改动求解结果：硬违反数与成本必须与关闭时完全一致
    assert on["hard_violations"] == off["hard_violations"]
    assert on["cost"] == off["cost"]
    assert on["citation_precision"] == 1.0
    assert on["explanation_citations"] > 0
    assert off["citation_precision"] is None
