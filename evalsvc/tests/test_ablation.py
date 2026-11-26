from evalsvc.ablation import run_ablations
from evalsvc.scenarios import ScenarioSpec


def test_incremental_ablation_compares_same_perturbation():
    spec = ScenarioSpec(scenario_id="cc-test", template="call_center", size=20, seed=1, feasible=True)
    rows = [r for r in run_ablations([spec], time_limit_s=2.0) if r["variant"].startswith("incremental")]
    assert {r["variant"] for r in rows} == {"incremental_off", "incremental_on"}
    for row in rows:
        assert "error" not in row, row
        assert row["hard_violations"] == 0
        assert isinstance(row["changed_assignments"], int)
    # 同一扰动、同一基线：启用改动最小化的改动量不应多于关闭时
    changed = {r["variant"]: r["changed_assignments"] for r in rows}
    assert changed["incremental_on"] <= changed["incremental_off"]
