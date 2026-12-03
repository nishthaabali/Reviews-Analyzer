"""A stand-in for the ``pulse`` CLI in job-worker tests (no LLM, no network).

Usage: ``python job_stub.py <plan.json> <result.json>``. The plan lists one step per attempt
(the last step repeats): ``{"exit": 75, "retry_after": 30, "sleep": 0.1, "error": "...",
"lease_db": "...", "run_week": "..."}``. Each call appends the lease owner it was given to
``<plan.json>.calls``. With ``lease_db`` the stub holds the week's lease like the real CLI.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def main() -> int:
    plan_path, result_path = Path(sys.argv[1]), Path(sys.argv[2])
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    calls = plan_path.with_name(plan_path.name + ".calls")
    n = len(calls.read_text(encoding="utf-8").splitlines()) if calls.exists() else 0
    with calls.open("a", encoding="utf-8") as fh:
        fh.write(os.environ.get("PULSE_LEASE_OWNER", "") + "\n")
    steps = plan["steps"]
    step = steps[min(n, len(steps) - 1)]

    def work() -> int:
        time.sleep(step.get("sleep", 0))
        status = {0: "ok", 75: "paused", 130: "interrupted"}.get(step["exit"], "failed")
        body = {"status": status, "exit_code": step["exit"]}
        if "retry_after" in step:
            body["retry_after"] = step["retry_after"]
        if "error" in step:
            body["error"] = step["error"]
        if not step.get("no_result"):
            result_path.write_text(json.dumps(body), encoding="utf-8")
        return int(step["exit"])

    if step.get("lease_db"):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from pulse.store.lease import hold

        with hold(step["lease_db"], step["run_week"], ttl=step.get("ttl", 30)):
            return work()
    return work()


if __name__ == "__main__":
    sys.exit(main())
