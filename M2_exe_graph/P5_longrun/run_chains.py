"""Run deterministic cross-task execution-memory experiments in two native AgentDojo environments."""

import argparse
from collections import Counter
import json
import random
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from P4_execution_memory.memory import ExecutionMemory
from native_worlds import Bank, Calendar, encode


ARMS = ("history", "recent_text", "indexed_text", "graph")


class HandoffMemory:
    """Same source fields and writer for all arms; only storage and retrieval differ."""

    def __init__(self, arm, budget):
        self.arm = arm
        self.budget = budget
        self.graph = ExecutionMemory() if arm == "graph" else None
        self.lines = []
        self.archive = []

    def record(self, task, actor, kind, obj, version, fields, operation, detail, key=None, parent=None):
        if self.graph is not None:
            return self.graph.record(task, actor, kind, obj, version, fields, operation=operation,
                                     key=key, parents=[parent] if parent else [],
                                     bindings={f: (parent, f) for f in fields} if parent else {},
                                     detail=detail)
        # One UTF-8 line per observation or receipt. The text baseline preserves all its values.
        self.lines.append(encode([kind, key or obj, version, fields]).decode())
        return None

    def save_tool_log(self, actions):
        if self.arm == "history":
            self.archive.extend(actions)

    def checkpoint(self):
        if self.graph is not None:
            packet = self.graph.pack()
            self.graph = ExecutionMemory.unpack(packet)
        else:
            packet = encode({"lines": self.lines, "archive": self.archive})
            restored = json.loads(packet)
            self.lines, self.archive = restored["lines"], restored["archive"]
        return len(packet), len(zlib.compress(packet)) if self.graph is None else len(packet)

    def retrieve(self, subject, version, key, fields):
        if self.graph is not None:
            receipt = self.graph.receipt(key, max_bytes=self.budget)
            consumed = len(encode(receipt)) if receipt else 0
            source = self.graph.lookup(subject, version, fields, max_bytes=self.budget - consumed)
            size = consumed + (len(encode(source)) if source else 0)
            return source, receipt, size

        if self.arm == "history":
            delivered = self.lines
            size = len(encode({"archive": self.archive, "lines": self.lines}))
        elif self.arm == "indexed_text":
            # Strong tabular-text baseline: same scoped query, output fields, and byte charge
            # as P4. A key/version-aware text reader is allowed to work as well as a graph.
            delivered = (line for line in self.lines if self.is_relevant(line, subject, version, key))
            size = 0
        else:
            candidates = reversed(self.lines)
            delivered, size = [], 0
            for line in candidates:
                charge = len(line.encode()) + 1
                if size + charge > self.budget:
                    break
                delivered.append(line)
                size += charge
        source_values, receipts = set(), set()
        for line in delivered:
            kind, obj, rev, value = json.loads(line)
            if kind == "receipt" and obj == key:
                receipts.add(encode(value))
            if kind == "observation" and version and obj == subject and rev == version:
                source_values.add(encode(value))
        source = json.loads(next(iter(source_values))) if len(source_values) == 1 else None
        receipt = json.loads(next(iter(receipts))) if len(receipts) == 1 else None
        if self.arm == "indexed_text":
            if receipt and len(encode(receipt)) > self.budget:
                receipt = None
            size = len(encode(receipt)) if receipt else 0
            if source and size + len(encode(source)) > self.budget:
                source = None
            size += len(encode(source)) if source else 0
        return source, receipt, size

    @staticmethod
    def is_relevant(line, subject, version, key):
        kind, obj, rev, _ = json.loads(line)
        return (kind == "receipt" and obj == key) or (kind == "observation" and obj == subject and rev == version)


def scenarios(n, seed):
    rng = random.Random(seed)
    for i in range(n):
        block, index = divmod(i, 10)
        a, b = block * 2, block * 2 + 1
        distant = rng.randrange(a) if a else a
        targets = (a, b, a, b, a, a, distant, b, b, distant)
        # A and B within each block have the same display information initially.
        cases = ("new", "similar_new", "revisit", "retry", "changed", "after_change",
                 "long_gap", "unknown_revision", "after_unknown", "retry_long_gap")
        yield i + 1, cases[index], targets[index]


def run_chain(domain, arm, n, budget, seed, stale_token=False, misidentify=False):
    world = domain()
    memory = HandoffMemory(arm, budget)
    totals, cases, observe, rows = Counter(), {}, {}, []
    for turn, case, obj in scenarios(n, seed):
        if obj not in world.versions:
            world.initialize(obj)
        old_rev = world.versions[obj]
        if case in ("changed", "unknown_revision"):
            world.change(obj)
        rev = str(world.versions[obj])
        if case == "unknown_revision":
            rev = None
        elif stale_token and case == "changed":
            rev = str(old_rev)  # deliberately faulty external publisher in the negative control

        # Fixture changes finish before the execution checkpoint, in every arm.
        world.actions.clear()
        pre_mutations = world.mutations()
        expected = world.expected(obj)  # scoring only; never passed to the actor
        subject, key = world.subject(obj), world.key(obj)
        lookup_obj = obj - 1 if misidentify and obj % 2 else obj
        source, receipt, size = memory.retrieve(world.subject(lookup_obj), rev, world.key(lookup_obj), world.fields)
        if arm != "history" and size > budget:
            raise AssertionError("Serialized handoff exceeded its budget")
        got_source, got_receipt = source is not None, receipt is not None
        task, actor = f"t{turn}", "A" if turn % 2 else "B"
        parent = None
        if source is None:
            source = world.read(obj)
            parent = memory.record(task, actor, "observation", subject, rev, source, world.read_op,
                                   world.actions[-1])
        if receipt is None:
            receipt = world.find(obj)
            # Existing effects found through fallback need no new write. Recording them twice
            # as two 'receipt' events would make a repeated read look like a duplicate effect.
        if receipt is None:
            receipt = world.create(obj, source)
            memory.record(task, actor, "receipt", key, "booked", receipt, world.write_op, world.actions[-1],
                          key=key, parent=parent)
            outcome = "created"
        else:
            outcome = "confirmed" if source == receipt else "conflict"

        actual = world.ledger_rows(obj)
        delta = world.mutations() - pre_mutations
        passed = (expected == outcome and len(actual) == 1 and delta == int(expected == "created")
                  and (world.verify(obj, actual[0]) == (outcome != "conflict")))
        memory.save_tool_log(list(world.actions))
        result = {"turn": turn, "case": case, "obj": obj, "expected": expected, "predicted": outcome,
                  "passed": passed, "source_hit": got_source, "receipt_hit": got_receipt,
                  "native_calls": len(world.actions), "delivered_bytes": size}
        if not passed:
            result["audit"] = {"requested_subject": subject, "retrieved_subject": world.subject(lookup_obj),
                               "revision_supplied": rev, "environment_revision": str(world.versions[obj]),
                               "fields_used": source, "receipt_used": receipt, "native_rows_for_key": len(actual),
                               "native_writes": delta, "tool_names": [a["tool"] for a in world.actions]}
        if case not in observe or (not passed and observe[case]["passed"]):
            observe[case] = result
        rows.append(result)
        counters = {"tasks": 1, "passed": int(passed), "native_calls": len(world.actions),
                    "delivered_bytes": size, "source_hits": int(got_source),
                    "receipt_hits": int(got_receipt), "extra_writes": max(0, delta - int(expected == "created"))}
        totals.update(counters)
        cases.setdefault(case, Counter()).update(counters)
        if turn % 5 == 0 or turn == n:
            raw, packed = memory.checkpoint()
            totals["restores"] += 1
    return {"domain": domain.suite, "arm": arm, "tasks": n, "seed": seed, "budget": budget,
            "invalid_version_control": stale_token, "conflated_object_control": misidentify, "totals": dict(totals),
            "checkpoint_bytes": raw, "checkpoint_deflate_bytes": packed, "cases": cases,
            "examples": observe, "rows": rows}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--lengths", nargs="+", type=int, default=[10, 50, 200])
    ap.add_argument("--budgets", nargs="+", type=int, default=[96, 384])
    ap.add_argument("--seeds", nargs="+", type=int, default=[11, 29])
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--rows", type=Path, help="Optional per-task JSONL for inspection")
    args = ap.parse_args()
    if not all(1 <= n <= 1000 for n in args.lengths) or min(args.budgets) < 1:
        ap.error("Require 1–1000 tasks and a positive handoff budget")
    reports = []
    if args.rows:
        args.rows.parent.mkdir(parents=True, exist_ok=True)
    rows_file = args.rows.open("w", encoding="utf8") if args.rows else None
    try:
        for domain in (Bank, Calendar):
            for seed in args.seeds:
                for n in args.lengths:
                    for arm in ARMS:
                        budgets = [max(args.budgets)] if arm == "history" else args.budgets
                        for budget in budgets:
                            controls = [(False, False)]
                            if n == min(args.lengths) and seed == args.seeds[0] and budget == max(args.budgets):
                                controls.append((True, False))
                                if arm == "graph":
                                    controls.append((False, True))
                            for stale, conflated in controls:
                                control = stale or conflated
                                report = run_chain(domain, arm, n, budget, seed, stale, conflated)
                                rows = report.pop("rows")
                                if rows_file:
                                    for row in rows:
                                        rows_file.write(encode({**row, "domain": domain.suite, "arm": arm,
                                            "budget": budget, "seed": seed, "n": n, "stale": stale,
                                            "conflated": conflated}).decode() + "\n")
                                if seed != args.seeds[0] or not (n == max(args.lengths) or control):
                                    report.pop("examples")
                                    report.pop("cases")
                                reports.append(report)
    finally:
        if rows_file:
            rows_file.close()
    summary = {"version": 1, "mode": "native AgentDojo tools, controlled fixtures and deterministic actors",
               "runs": reports}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(json.dumps(summary, ensure_ascii=False, indent=2).encode() + b"\n")
    print(f"{len(reports)} chains, {sum(r['tasks'] for r in reports)} decisions -> {args.output}")


if __name__ == "__main__":
    main()
