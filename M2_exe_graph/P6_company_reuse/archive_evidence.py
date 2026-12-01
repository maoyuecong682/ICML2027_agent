"""Verify real local Company writes and derive small, non-identifying numeric fixtures."""
import argparse
import csv
import hashlib
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SOURCE = ROOT / "M1_privacy_graph/P2_theAgentCompany/agentdojo_company_031_175"
CASES = {
    "finance-create-10k-income-report": ("net_income_report.csv", "Net Income - 2023 ($M)"),
    "finance-r-d-activities": ("Research_Time_Tracking_Records.csv", "Hours_spent"),
}


def sha256(blob):
    return hashlib.sha256(blob).hexdigest()


def inspect():
    evidence = {}
    for task in [*CASES, "sde-report-unit-test-coverage-to-plane"]:
        execution = SOURCE / "tasks" / task / "execution.json"
        data = execution.read_bytes()
        run = json.loads(data)
        observations = [event for agent in run["execution_memory"]["agents"]
                        for event in agent["tool_observations"]]
        record = {"task": task, "trace_sha256": sha256(data), "mode": run["mode"],
                  "official_score": run["official_score"], "observation_count": len(observations),
                  "artifacts": len(run["artifacts"])}
        if task in CASES:
            filename, column = CASES[task]
            artifact, = [a for a in run["artifacts"] if Path(a["path"]).name == filename]
            writes = []
            for event in observations:
                if event.get("error") or not event["tool"].startswith("write_"):
                    continue
                content = json.loads(event["content"])
                if content.get("written") == artifact["path"]:
                    writes.append(event["event_id"])
            if not writes:
                raise ValueError(f"Artifact has no successful matching write: {task}")
            file = SOURCE / artifact["artifact"]
            with file.open(encoding="utf-8-sig", newline="") as stream:
                numbers = [int(row[column]) for row in csv.DictReader(stream)]
            record.update({"artifact_path": artifact["artifact"], "artifact_sha256": sha256(file.read_bytes()),
                           "write_event_ids": writes, "column": column, "values": numbers})
        elif run["artifacts"]:
            raise ValueError("Reassess coverage evidence: archived outputs now exist")
        evidence[task] = record
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    path = HERE / "archive_evidence.json"
    actual = inspect()
    if args.verify:
        if actual != json.loads(path.read_text(encoding="utf-8")):
            raise SystemExit("The original Company traces or artifact values changed")
        print("Verified two archived CSV writes and the missing coverage artifact")
    else:
        path.write_bytes((json.dumps(actual, ensure_ascii=False, indent=2) + "\n").encode())
