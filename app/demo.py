"""Walk through one incident over the HTTP API, as an on-call engineer would.

    python -m app.demo [--incident 4] [--decision approved]

Load the data first with `python -m app.sim.generate`.
"""

import argparse
import json
import os
import time
import urllib.request
from typing import Any

BASE_URL = os.environ.get("DEMO_URL", "http://localhost:8000")
HEADERS = {"X-API-Key": os.environ.get("API_KEY", ""), "Content-Type": "application/json"}


def request(method: str, path: str, body: dict | None = None) -> Any:
    data = json.dumps(body).encode() if body else None
    call = urllib.request.Request(BASE_URL + path, data=data, headers=HEADERS, method=method)
    return urllib.request.urlopen(call, timeout=600)


def get(path: str) -> Any:
    return json.load(request("GET", path))


def follow(run_id: str) -> dict:
    """Print steps as they happen and return the final status event."""
    event = ""
    for raw in request("GET", f"/runs/{run_id}/events"):
        key, _, value = raw.decode().strip().partition(": ")
        if key == "event":
            event = value
        elif key == "data" and event == "status":
            return json.loads(value)
        elif key == "data":
            step = json.loads(value)
            what = step["tool_name"] or step["step_type"]
            print(f"  {step['seq']:>3}  {step['agent']:<24}{what}")
    raise RuntimeError("the event stream ended early")


def main() -> None:
    parser = argparse.ArgumentParser(description="Diagnose one incident over the API.")
    parser.add_argument("--incident", type=int, default=4, help="1 to 6 (default: 4)")
    parser.add_argument("--decision", choices=("approved", "rejected"), help="skip the question")
    args = parser.parse_args()

    incidents = sorted(get("/incidents"), key=lambda row: row["window_start"])
    incident = incidents[args.incident - 1]
    print(f"INCIDENT  {incident['severity']}  {incident['title']}\n{incident['description']}\n")

    run_id = json.load(request("POST", f"/incidents/{incident['id']}/diagnose"))["run_id"]
    print("AGENT STEPS")
    status = follow(run_id)
    if status["status"] != "awaiting_approval":
        raise SystemExit(f"run {status['status']}: {status['error']}")

    run = get(f"/runs/{run_id}")
    diagnosis, plan = run["result"]["diagnosis"], run["result"]["plan"]
    print(f"\nDIAGNOSIS  (by {run['model']}, confidence {diagnosis['confidence']})")
    print(f"{diagnosis['root_cause']}\n\nPLAN  (runbook: {plan['runbook_title']})")
    for number, step in enumerate(plan["steps"], start=1):
        print(f"  {number}. [{step['risk']} risk] {step['action']}")

    decision = args.decision
    if not decision:
        decision = "approved" if input("\nApprove? [y/N] ").lower() == "y" else "rejected"
    body = {"decision": decision, "decided_by": "demo"}
    request("POST", f"/approvals/{status['approval_id']}", body)
    while (run := get(f"/runs/{run_id}"))["status"] == "running":
        time.sleep(0.2)
    print(f"\n{decision.upper()}  run {run['status']}")
    for line in run["result"].get("executed", []):
        print(f"  {line}")


if __name__ == "__main__":
    main()
