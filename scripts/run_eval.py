"""一键评测：3 模板 × 20/100/500 × seed 1 × 三方法，并下载 json/csv/md 报告。

前置：eval 服务(8004) 已启动，LLM 走 mock，不访问外网。
"""

import json
import time

import httpx

BASE = "http://localhost:8004"


def main() -> int:
    with httpx.Client(timeout=60) as client:
        job_id = client.post(
            f"{BASE}/v1/eval-jobs",
            json={
                "templates": ["call_center", "chain_store", "hospital"],
                "sizes": [20, 100, 500],
                "seeds": [1],
                "methods": ["greedy", "cp_sat", "llm_direct"],
                "include_ablations": True,
            },
        ).json()["job_id"]
        while True:
            body = client.get(f"{BASE}/v1/eval-jobs/{job_id}").json()
            if body["status"] in {"succeeded", "failed", "timeout", "cancelled"}:
                break
            time.sleep(2)
        if body["status"] != "succeeded":
            print(json.dumps(body.get("error") or {"status": body["status"]}, ensure_ascii=False, indent=2))
            return 1
        print(json.dumps(body["result"]["summary"], ensure_ascii=False, indent=2))
        for fmt in ("json", "csv", "md"):
            path = body["result"]["artifacts"][fmt]
            data = client.get(f"{BASE}/v1/eval-jobs/{job_id}/report", params={"format": fmt}).content
            with open(path, "wb") as fh:
                fh.write(data)
        print("reports written:", body["result"]["artifacts"])
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
