r"""Simple end-to-end runtime check for LexGuard contract text jobs.

Usage:
    .\.venv\Scripts\python.exe tools\contract_timing.py contracts\*.txt
    .\.venv\Scripts\python.exe tools\contract_timing.py contracts\demo.txt --runs 3
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def request_json(url: str, method: str = "GET", payload: dict | None = None) -> dict:
    body = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        value = json.loads(response.read().decode("utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError("LexGuard returned an unexpected response.")
    return value


def run_once(base_url: str, path: Path, timeout: float) -> dict:
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"Contract is empty: {path.name}")

    started = time.perf_counter()
    submitted = request_json(
        f"{base_url}/api/contracts/text",
        "POST",
        {"contract_text": text},
    )
    job_id = submitted.get("job_id")
    if not isinstance(job_id, str) or not job_id:
        raise RuntimeError("LexGuard did not return a job ID.")

    deadline = started + timeout
    while time.perf_counter() < deadline:
        job = request_json(f"{base_url}/api/jobs/{job_id}")
        status = job.get("status")
        if status in {"complete", "failed"}:
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            return {
                "contract": path.name,
                "characters": len(text),
                "job_id": job_id,
                "status": status,
                "runtime_ms": elapsed_ms,
                "error": job.get("error") if status == "failed" else None,
            }
        time.sleep(0.25)
    raise TimeoutError(f"Timed out after {timeout:g}s: {path.name}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure LexGuard contract runtime.")
    parser.add_argument("contracts", nargs="+", type=Path, help="TXT contract files")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--output", type=Path, default=Path("contract-timing.json"))
    args = parser.parse_args()

    if args.runs < 1 or args.timeout <= 0:
        parser.error("--runs must be at least 1 and --timeout must be positive")
    paths = [path.resolve() for path in args.contracts]
    missing = [
        path.name
        for path in paths
        if not path.is_file() or path.suffix.lower() != ".txt" or "with-preamble" in path.name
    ]
    if missing:
        parser.error("Only existing no-preamble .txt files are supported: " + ", ".join(missing))

    rows: list[dict] = []
    for path in paths:
        for run in range(1, args.runs + 1):
            try:
                row = run_once(args.base_url.rstrip("/"), path, args.timeout)
            except (OSError, urllib.error.URLError, ValueError, RuntimeError, TimeoutError) as exc:
                row = {
                    "contract": path.name,
                    "characters": path.stat().st_size,
                    "job_id": None,
                    "status": "error",
                    "runtime_ms": None,
                    "error": type(exc).__name__,
                }
            row["run"] = run
            rows.append(row)
            print(f"{path.name} run {run}: {row['status']} ({row['runtime_ms']} ms)")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"base_url": args.base_url, "results": rows}, indent=2) + "\n", encoding="utf-8")
    csv_path = args.output.with_suffix(".csv")
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["contract", "run", "characters", "status", "runtime_ms", "job_id", "error"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"Saved {args.output}")
    print(f"Saved {csv_path}")
    return 0 if all(row["status"] == "complete" for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
