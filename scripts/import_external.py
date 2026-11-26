"""外部数据集导入：NSPLib ``.nsp`` / INRC-II XML → ``ScheduleProblem`` JSON，可选上传。

示例::

    .\\.venv\\Scripts\\python.exe scripts\\import_external.py ^
        --format nsp --input data\\external\\nsp\\extracted\\N25_1.nsp --start 2026-12-07 ^
        --output artifacts\\nsp_n25.json --upload --name "NSPLib n025"

    .\\.venv\\Scripts\\python.exe scripts\\import_external.py ^
        --format inrc2 --input data\\external\\inrc2\\extracted\\n005w4 --start 2026-12-07 ^
        --output artifacts\\inrc2_n005w4.json --upload --name "INRC-II n005w4"
"""

import argparse
import json
from datetime import date
from pathlib import Path

import httpx

from evalsvc.importers.inrc2 import load_inrc2
from evalsvc.importers.inrc2 import to_schedule_problem as inrc2_problem
from evalsvc.importers.nsp import load_nsp
from evalsvc.importers.nsp import to_schedule_problem as nsp_problem


def main() -> int:
    parser = argparse.ArgumentParser(description="Import external datasets into ScheduleProblem JSON")
    parser.add_argument("--format", choices=["nsp", "inrc2"], default="nsp")
    parser.add_argument(
        "--input", required=True, type=Path, help=".nsp 文件，或含 Sc-/WD-/H0- XML 的实例目录"
    )
    parser.add_argument("--start", required=True, help="horizon 起始日期 YYYY-MM-DD")
    parser.add_argument("--output", type=Path, help="输出 JSON 路径；省略时打印到 stdout")
    parser.add_argument("--upload", action="store_true", help="上传到数据服务 /v1/scenarios")
    parser.add_argument("--data-url", default="http://localhost:8003")
    parser.add_argument("--name", help="上传时的场景名称（--upload 必填）")
    args = parser.parse_args()

    start = date.fromisoformat(args.start)
    if args.format == "inrc2":
        instance = load_inrc2(args.input)
        problem = inrc2_problem(instance, start=start)
        scenario = instance.scenario
        summary = (
            f"{scenario.name}: {len(scenario.nurses)} nurses, {scenario.weeks} weeks, "
            f"{len(problem.demand_intervals)} demand intervals"
        )
    else:
        instance = load_nsp(args.input)
        problem = nsp_problem(instance, start=start)
        summary = (
            f"{args.input}: {instance.nurses} nurses, {instance.days} days, "
            f"{instance.total_required} required shifts"
        )

    payload = problem.model_dump(mode="json")
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {args.output} ({summary})")
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    if args.upload:
        if not args.name:
            parser.error("--upload 需要 --name")
        with httpx.Client(timeout=30) as client:
            resp = client.post(
                f"{args.data_url}/v1/scenarios",
                json={"name": args.name, "template": problem.template, "payload": payload},
            )
        resp.raise_for_status()
        print(json.dumps(resp.json(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
