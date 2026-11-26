import csv
import math
from dataclasses import dataclass
from pathlib import Path


@dataclass
class DemandInterval:
    """CSV 导入用轻量 DTO；ORM 持久化模型见 ``data_service.models.DemandInterval``。"""

    date: str
    interval_start: str
    arrivals: int


def _erlang_c(n: int, traffic: float) -> float:
    """Erlang C：到达全部阻塞的概率。traffic = λ * AHT（爱尔兰）。

    在对数域用 lgamma 计算，避免 n 较大时阶乘溢出。
    """
    if n <= traffic:
        return 1.0
    log_traffic = math.log(traffic)
    logs = [k * log_traffic - math.lgamma(k + 1) for k in range(n)]
    log_blocked = n * log_traffic - math.lgamma(n + 1) + math.log(n / (n - traffic))
    logs.append(log_blocked)
    peak = max(logs)
    total = sum(math.exp(value - peak) for value in logs)
    return math.exp(log_blocked - peak) / total


def required_agents(
    arrivals: float,
    *,
    aht_s: float = 240,
    target_sl: float = 0.8,
    target_answer_s: float = 20,
    interval_min: int = 30,
    max_agents: int = 200,
) -> int:
    """按 Erlang C 求满足“目标时间内接通率 ≥ target_sl”的最小坐席数。

    服务水平的常用近似：SL(n) = 1 - C(n) * exp(-(n - traffic) * target_answer_s / aht_s)
    """
    numbers = (arrivals, aht_s, target_sl, target_answer_s, interval_min, max_agents)
    if arrivals is None or not all(math.isfinite(value) for value in numbers):
        raise ValueError("需求参数必须为有限数值")
    if arrivals <= 0 or aht_s <= 0 or interval_min <= 0:
        return 0
    lam = float(arrivals) / (interval_min * 60)
    traffic = lam * aht_s
    if traffic >= max_agents:
        return max_agents
    for n in range(1, max_agents + 1):
        if n <= traffic:
            continue
        sl = 1 - _erlang_c(n, traffic) * math.exp(-(n - traffic) * target_answer_s / aht_s)
        if sl >= target_sl:
            return n
    return max_agents


def import_arrivals_csv(path: str | Path, *, interval_min: int = 30) -> list[DemandInterval]:
    """读取到达量 CSV（列 date / interval_start / arrivals），转成 DemandInterval 列表。"""
    out: list[DemandInterval] = []
    with Path(path).open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        missing = {"date", "interval_start", "arrivals"} - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"到达量 CSV 缺少列: {sorted(missing)}")
        for row in reader:
            out.append(
                DemandInterval(
                    date=str(row["date"]),
                    interval_start=str(row["interval_start"]),
                    arrivals=int(row["arrivals"]),
                )
            )
    return out
