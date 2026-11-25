import csv
import json
from pathlib import Path

ARTIFACT_DIR = Path("artifacts")


def write_report(job_id: str, payload: dict) -> dict[str, str]:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    rows = payload["rows"]
    json_path = ARTIFACT_DIR / f"{job_id}.json"
    csv_path = ARTIFACT_DIR / f"{job_id}.csv"
    md_path = ARTIFACT_DIR / f"{job_id}.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    fieldnames = sorted({k for row in rows for k in row})
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    lines = ["# 评测报告", "", "## 汇总", ""]
    for key, value in payload["summary"].items():
        lines.append(f"- {key}: {value}")
    lines += ["", "## 明细", "", "| " + " | ".join(fieldnames) + " |", "|" + "---|" * len(fieldnames)]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(k, "")) for k in fieldnames) + " |")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"json": str(json_path), "csv": str(csv_path), "md": str(md_path)}
