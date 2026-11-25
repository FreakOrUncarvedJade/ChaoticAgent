import json
from functools import lru_cache
from pathlib import Path

from ssa.constraints.dsl.models import ScheduleProblem

TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates"
TEMPLATE_NAMES = ("call_center", "chain_store", "hospital")


@lru_cache
def _load_cached(name: str) -> ScheduleProblem:
    if name not in TEMPLATE_NAMES:
        raise ValueError(f"未知模板: {name}")
    raw = json.loads((TEMPLATE_DIR / f"{name}.json").read_text(encoding="utf-8"))
    return ScheduleProblem.model_validate(raw)


def load_template(name: str) -> ScheduleProblem:
    return _load_cached(name).model_copy(deep=True)
