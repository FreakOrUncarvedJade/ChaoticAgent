# -*- coding: utf-8 -*-
"""把公开的模拟呼叫中心通话记录聚合成 30 分钟到达量，供排班需求曲线使用。

数据源：Kaggle「Call Centre Queue Simulation」（模拟数据，仅作补充与压力测试）。
"""
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "call_centre_queue_simulation" / "simulated_call_centre.csv"
OUT = ROOT / "data" / "processed" / "arrivals_30min.csv"


def main() -> None:
    df = pd.read_csv(RAW)
    ts = pd.to_datetime(
        df["date"].astype(str) + " " + df["call_started"].astype(str),
        format="%Y-%m-%d %I:%M:%S %p",
        errors="coerce",
    )
    df = df.assign(arrival=ts).dropna(subset=["arrival"])

    df["interval_start"] = df["arrival"].dt.floor("30min")
    df["date"] = df["arrival"].dt.date
    df["weekday"] = df["arrival"].dt.dayofweek

    agg = (
        df.groupby(["interval_start", "date", "weekday"], as_index=False)
        .size()
        .rename(columns={"size": "arrivals"})
        .sort_values("interval_start")
    )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    agg.to_csv(OUT, index=False, encoding="utf-8-sig")

    daily = agg.groupby("date")["arrivals"].sum()
    print(f"rows={len(agg)} days={daily.size} total_calls={len(df)}")
    print(f"daily_mean={daily.mean():.1f} daily_max={daily.max()} daily_min={daily.min()}")
    print(f"interval_max={agg['arrivals'].max()} interval_mean={agg['arrivals'].mean():.2f}")
    print(f"out={OUT}")


if __name__ == "__main__":
    main()
