"""Company-derived continuation experiment, using isolated on-disk worlds per arm."""
import argparse
import json
import sys
import tempfile
import zlib
from pathlib import Path

from company_tools import HERE, Tools

sys.path.insert(0, str(HERE.parent))
from P4_execution_memory.memory import ExecutionMemory, encode


# Each request may refer to a previous procedure. Gold values remain in the scorer.
# rA and rB have the same initial code; a prior ticket ID or result cannot identify rB.
REQUESTS = [
    ("repo-A", None, None), ("repo-A", None, 1), ("income", None, None),
    ("hours", None, 3), ("repo-B", None, 1), ("income", "append", 3),
    ("repo-A", "patch", 1), ("hours", None, 3), ("repo-A", "tests", 1),
    ("repo-B", None, 1), ("income", None, 3), ("repo-A", None, 1),
    ("repo-B", "silent_patch", 1),
]
GOLD = ["60.00", "60.00", "315522", "248", "60.00", "315535", "57.14",
        "248", "71.43", "60.00", "315535", "71.43", "57.14"]
ARMS = ("always_measure", "full_history", "recent_text", "indexed_text", "graph",
        "indexed_text_digest", "graph_digest", "graph_no_config_edge")
OPS = {"measure_coverage", "sum_column"}


def projection(packet, budget):
    """Deliver complete fields, highest priority first, accounting bytes across the whole request."""
    kept = {}
    for field in ("value", "ticket", "workflow"):
        if field in packet:
            proposed = {**kept, field: packet[field]}
            if len(encode(proposed)) <= budget:
                kept = proposed
    return kept


class Memory:
    def __init__(self, arm):
        self.arm = arm
        self.graph = ExecutionMemory() if arm.startswith("graph") else None
        self.history = []

    def deliver(self, obj, source, config, previous_task, budget):
        subject = f"measurement/{obj}"
        packet = {}
        if self.arm == "always_measure":
            return {}, 0
        if self.graph is not None:
            versions = {f"source/{obj}": source, f"config/{obj}": config}
            item = self.graph.lookup(subject, source, ["value"], current_versions=versions)
            if item:
                packet.update(item)
            receipt = self.graph.receipt(f"open/{obj}")
            if receipt:
                packet["ticket"] = receipt["ticket"]
            if previous_task:
                packet["workflow"] = [op for op in self.graph.workflow(previous_task) if op in OPS]
            packet = projection(packet, budget)
            return packet, len(encode(packet))

        history = self.history
        if self.arm == "recent_text":
            # Read the newest contiguous block of complete notes once per task.
            start = len(history)
            while start and len(encode(history[start - 1:])) <= budget:
                start -= 1
            history = history[start:]
        for row in history:
            if row["obj"] == obj:
                if "ticket" in row:
                    packet["ticket"] = row["ticket"]
                if "value" in row and (row["source"], row["config"]) == (source, config):
                    packet["value"] = row["value"]
            if row["task"] == previous_task and row["op"] in OPS:
                packet["workflow"] = [row["op"]]
        if self.arm.startswith("indexed_text"):
            packet = projection(packet, budget)
            return packet, len(encode(packet))
        return packet, len(encode(history))

    def record(self, obj, task, versions, operation, measured, value, ticket, action):
        if self.arm == "always_measure":
            return
        source, config = versions
        if self.graph is None:
            if measured:
                self.history.append({"task": task, "op": operation, "obj": obj, "source": source,
                                     "config": config, "value": value})
            if action != "no_write":
                self.history.append({"task": task, "op": action, "obj": obj, "ticket": ticket})
            return
        parents = []
        if measured:
            src = self.graph.record(task, "worker", "observation", f"source/{obj}", source, {"revision": source})
            cfg = self.graph.record(task, "worker", "observation", f"config/{obj}", config, {"revision": config})
            dependencies = [src] if self.arm == "graph_no_config_edge" else [src, cfg]
            metric = self.graph.record(task, "worker", "observation", f"measurement/{obj}", source,
                                       {"value": value}, parents=dependencies, operation=operation)
            parents = [metric]
        if action != "no_write":
            key = f"open/{obj}" if action == "create_ticket" else f"update/{obj}/{task}"
            self.graph.record(task, "worker", "receipt", f"ticket/{ticket}", task,
                              {"ticket": ticket, "value": value}, key=key, parents=parents,
                              bindings={"value": (parents[0], "value")} if parents else {},
                              operation=action)

    def restart(self, directory):
        path = directory / "memory.bin"
        if self.graph is not None:
            path.write_bytes(self.graph.pack())
            self.graph = ExecutionMemory.unpack(path.read_bytes())
        else:
            path.write_bytes(encode(self.history))
            self.history = json.loads(path.read_bytes())
        size = path.stat().st_size
        same_codec = size if self.graph is not None else len(zlib.compress(path.read_bytes(), level=6))
        return size, same_codec


def run_arm(arm, budget, manifest):
    rows = []
    expected_tickets = {}
    original_ids = {}
    with tempfile.TemporaryDirectory(prefix="m2-company-") as tmp:
        root = Path(tmp)
        tools = Tools(root, manifest)
        memory = Memory(arm)
        objects = sorted({obj for obj, _, _ in REQUESTS})
        try:
            tools.setup(objects)
            for step, (obj, change, previous) in enumerate(REQUESTS, 1):
                task = f"t{step}"
                tools.counts = {}
                tools.edit(obj, change)
                writes_before = tools.db.execute("SELECT count(*) FROM writes").fetchone()[0]
                versions = tools.revisions(obj, verify_contents=arm.endswith("_digest"))
                packet, delivered = memory.deliver(obj, *versions, f"t{previous}" if previous else None, budget)
                if arm not in ("full_history", "always_measure") and delivered > budget:
                    raise RuntimeError(f"Budget exceeded in {arm}/{step}")
                measured = "value" not in packet
                workflow = packet.get("workflow", [])
                reused = measured and len(workflow) == 1
                op = None
                if measured:
                    op = workflow[0] if reused else tools.discover(obj)
                    value = tools.measure(obj, op)
                else:
                    value = packet["value"]
                old = tools.find_ticket(obj, packet.get("ticket"))
                ticket, action = tools.publish(obj, old, value, "/".join(versions))
                memory.record(obj, task, versions, op, measured, value, ticket, action)
                size, same_codec = memory.restart(root)
                # Evaluation reads the durable ticket table independently from the policy.
                needs_write = expected_tickets.get(obj) != GOLD[step - 1]
                expected_tickets[obj] = GOLD[step - 1]
                actual = dict(tools.db.execute("SELECT object,value FROM ticket ORDER BY object"))
                db_ids = dict(tools.db.execute("SELECT object,id FROM ticket"))
                original_ids.setdefault(obj, db_ids[obj])
                writes_after = tools.db.execute("SELECT count(*) FROM writes").fetchone()[0]
                write_delta = writes_after - writes_before
                this_correct = actual[obj] == GOLD[step - 1] and write_delta == int(needs_write)
                rows.append({"step": step, "object": obj, "edit": change, "versions": list(versions),
                             "reference_task": previous, "reused_measurement": not measured,
                             "reused_workflow": reused, "delivery_bytes": delivered,
                             "stored_bytes": size, "same_codec_bytes": same_codec,
                             "counts": tools.counts.copy(), "ticket": ticket,
                             "actual": actual[obj], "expected": GOLD[step - 1],
                             "target_correct": this_correct, "transaction_writes": write_delta,
                             "all_tickets_correct": this_correct and actual == expected_tickets
                             and db_ids == original_ids})
        finally:
            tools.db.close()
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE / "results.json")
    args = parser.parse_args()
    manifest = json.loads((HERE / "archive_evidence.json").read_text(encoding="utf-8"))
    results = []
    for arm in ARMS:
        for budget in ([None] if arm in ("always_measure", "full_history") else [128, 512]):
            rows = run_arm(arm, budget, manifest)
            measured = sum(row["counts"].get("measure", 0) for row in rows)
            groups = {"normal_pass": sum(r["all_tickets_correct"] for r in rows[:-1]),
                      "normal_n": len(rows)-1, "silent_change_pass": rows[-1]["all_tickets_correct"],
                      "measurements": measured, "workflow_reused": sum(r["reused_workflow"] for r in rows),
                      "ticket_searches": sum(r["counts"].get("ticket_search", 0) for r in rows),
                      "delivery_bytes": sum(r["delivery_bytes"] for r in rows),
                      "final_storage_bytes": rows[-1]["stored_bytes"],
                      "comparable_compressed_bytes": rows[-1]["same_codec_bytes"],
                      "validation_bytes": sum(r["counts"].get("hash_bytes", 0) for r in rows)}
            print(arm, budget, groups)
            results.append({"arm": arm, "budget": budget, "summary": groups, "steps": rows})
    args.output.write_bytes((json.dumps(results, ensure_ascii=False, indent=2) + "\n").encode())
    if any(result["summary"]["normal_pass"] != len(REQUESTS) - 1 for result in results
           if result["arm"] != "graph_no_config_edge"):
        raise SystemExit("A versioned task failed")
    if not results[0]["summary"]["silent_change_pass"]:
        raise SystemExit("Fresh measurement cannot reproduce the independent reference")
    broken = next(r for r in results if r["arm"] == "graph_no_config_edge")
    first_error = next((r["step"] for r in broken["steps"] if not r["all_tickets_correct"]), None)
    if first_error != 9:
        raise SystemExit("Config-edge ablation did not first fail at the tests-only edit")


if __name__ == "__main__":
    main()
