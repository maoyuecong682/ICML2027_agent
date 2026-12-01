"""Induce value-free workflows from completed Company-style tasks and run them on new objects."""
import argparse
import csv
import hashlib
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from P4_execution_memory.memory import ExecutionMemory, encode
from P6_company_reuse.company_tools import CODE, Tools, measure_coverage


OPS = {
    "sum_column": {"goal": "total", "needs": "csv"},
    "measure_coverage": {"goal": "coverage", "needs": "code_and_tests"},
    "count_rows": {"goal": "rows", "needs": "csv"},
}

# Fixture numbers and project paths identify independently runnable source objects.
OBJECTS = {
    "s0": ("train", "ledger", {"old_units": [91, 33]}, False),
    "s1": ("train", "manual", None, True),
    "s2": ("train", "hours", {"old_hours": [81, 5]}, False),
    "s3": ("train", "audit", None, True),
    "n0": ("east", "weekly", {"units": [11, 17], "discount": [2, 3]}, False),
    "n1": ("west", "weekly", None, True),
    "n2": ("east", "effort", {"staff_hours": [3, 9, 7]}, False),
    "n3": ("east", "hybrid", {"score": [2, 8]}, True),
    "n4": ("west", "image", None, False),
}
TRAIN = [
    ("train", "ledger", "total", "old_units"), ("train", "manual", "coverage", None),
    ("train", "hours", "total", "old_hours"), ("train", "audit", "coverage", None),
]
# These inputs contain no exemplar IDs. Scoring data does not enter lookup or execution.
REQUESTS = [
    ("east", "weekly", "total", "units"), ("west", "weekly", "coverage", None),
    (None, "weekly", "coverage", None), ("east", "effort", "total", None),
    ("east", "weekly", "rows", None), ("east", "hybrid", "auto", None),
    ("west", "image", "total", None), ("west", "weekly", "coverage", None),
    ("east", "weekly", "total", "discount"), ("east", "weekly", "total", None),
    ("east", "hybrid", "coverage", None), ("west", "weekly", "coverage", None),
]
# Steps deliberately contain two equal display names, a new column, a new requested
# operation, and requests on which guessing should produce no external effect.
GOLD = [
    ("n0|sum_column|units", "28", 1), ("n1|measure_coverage|", "60.00", 1),
    ("ambiguous_object", None, 0), ("n2|sum_column|staff_hours", "19", 1),
    ("n0|count_rows|", "2", 1), ("ambiguous_goal", None, 0),
    ("unsupported", None, 0), ("n1|measure_coverage|", "80.00", 1),
    ("n0|sum_column|discount", "5", 1), ("ambiguous_column", None, 0),
    ("n3|measure_coverage|", "60.00", 1), ("n1|measure_coverage|", "80.00", 0),
]


class Blocked(Exception):
    pass


def skeleton(operation):
    fields = ["column", "object", "revision"]
    forward = {f: [0, f] for f in fields}
    return [
        {"operation": "bind_input", "kind": "observation", "fields": fields, "parents": [], "bindings": {}},
        {"operation": operation, "kind": "observation", "fields": fields + ["value"],
         "parents": [0], "bindings": forward},
        {"operation": "publish_ticket", "kind": "receipt", "fields": fields + ["ticket", "value"],
         "parents": [1], "bindings": {f: [1, f] for f in fields + ["value"]}},
    ]


class World:
    def __init__(self, root, objects):
        self.tools = Tools(root, {})
        self.root = root
        self.objects = {obj: OBJECTS[obj] for obj in objects}
        for obj, (_workspace, _label, columns, code) in self.objects.items():
            folder = root / obj
            folder.mkdir()
            if columns:
                with (folder / "data.csv").open("w", encoding="utf-8", newline="") as f:
                    writer = csv.writer(f)
                    writer.writerow(columns)
                    writer.writerows(zip(*columns.values()))
            if code:
                (folder / "quote.py").write_text(CODE, encoding="utf-8")
                (folder / "tests.json").write_text("[[3,7]]", encoding="utf-8")
        # The fallback actually opens a tool-catalog file and checks all contracts.
        (root / "catalog.json").write_bytes(encode(OPS))

    def resolve(self, workspace, label):
        self.tools.count("resolve")
        ids = [obj for obj, (ws, name, _, _) in self.objects.items()
               if name == label and (workspace is None or workspace == ws)]
        if len(ids) != 1:
            raise Blocked("ambiguous_object" if ids else "unsupported")
        return ids[0]

    def inspect(self, obj):
        self.tools.count("inspect")
        folder = self.root / obj
        features = []
        if (folder / "data.csv").exists():
            features.append("csv")
        if (folder / "quote.py").exists() and (folder / "tests.json").exists():
            features.append("code_and_tests")
        return features

    def cold(self, goal, features):
        self.tools.count("catalog_lookup")
        catalog = json.loads((self.root / "catalog.json").read_bytes())
        eligible = [op for op, definition in catalog.items()
                    if definition["needs"] in features and (goal == "auto" or definition["goal"] == goal)]
        if len(eligible) != 1:
            raise Blocked("ambiguous_goal" if eligible else "unsupported")
        return skeleton(eligible[0])

    def bind(self, obj, column, op):
        self.tools.count("bind_input")
        folder = self.root / obj
        paths = [folder / "quote.py", folder / "tests.json"] if op == "measure_coverage" else [folder / "data.csv"]
        if op == "sum_column":
            with paths[0].open(encoding="utf-8", newline="") as f:
                columns = next(csv.reader(f))
            if column is None and len(columns) == 1:
                column = columns[0]
            if column not in columns:
                raise Blocked("ambiguous_column" if column is None else "unknown_column")
        else:
            column = ""
        digest = hashlib.sha256()
        for path in paths:
            data = path.read_bytes()
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)
        return {"object": obj, "column": column, "revision": digest.hexdigest()}

    def measure(self, args, op):
        self.tools.count(op)
        folder = self.root / args["object"]
        if op == "measure_coverage":
            return measure_coverage(folder / "quote.py", folder / "tests.json")
        with (folder / "data.csv").open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        if op == "count_rows":
            return str(len(rows))
        if op == "sum_column":
            return str(sum(int(row[args["column"]]) for row in rows))
        raise ValueError(op)

    def execute(self, program, obj, column):
        outputs = []
        metric = program[1]["operation"]
        for step in program:
            args = {field: outputs[i][name] for field, (i, name) in step["bindings"].items()}
            op = step["operation"]
            if op == "bind_input":
                result = self.bind(obj, column, metric)
            elif op in OPS:
                result = {**args, "value": self.measure(args, op)}
            elif op == "publish_ticket":
                key = "|".join([args["object"], metric, args["column"]])
                old = self.tools.find_ticket(key, None)
                ticket, _ = self.tools.publish(key, old, args["value"], args["revision"])
                result = {**args, "ticket": ticket}
            else:
                raise ValueError(op)
            if set(result) != set(step["fields"]):
                raise ValueError("Unexpected output schema")
            outputs.append(result)
        return outputs


def train(world):
    graph = ExecutionMemory()
    flat = []
    for i, (workspace, label, goal, column) in enumerate(TRAIN):
        task = f"history-{i}"
        obj = world.resolve(workspace, label)
        plan = world.cold(goal, world.inspect(obj))
        outputs = world.execute(plan, obj, column)
        events = []
        for step, fields in zip(plan, outputs):
            bindings = {k: (events[j], source) for k, (j, source) in step["bindings"].items()}
            event = graph.record(task, "worker", step["kind"], fields["object"], fields["revision"], fields,
                                 bindings=bindings, operation=step["operation"],
                                 key=task if step["kind"] == "receipt" else None)
            events.append(event)
            flat.append({"task": task, "id": event, "operation": step["operation"], "kind": step["kind"],
                         "fields": fields, "sources": bindings})
    return graph.pack(), encode(flat)


def induce(blob, arm):
    """Select completed histories, remove values, and retain field-to-field links."""
    if arm == "none":
        return []
    if arm.startswith("graph"):
        graph = ExecutionMemory.unpack(blob)
        programs = [graph.workflow_template(e["task"], [e["id"]]) for e in graph.events()
                    if e["kind"] == "receipt"]
        if arm == "graph_drop_binding":
            for p in programs:
                if p[1]["operation"] == "sum_column":
                    del p[-1]["bindings"]["value"]
        return programs
    flat = json.loads(blob)
    programs = []
    for end in (e for e in flat if e["kind"] == "receipt"):
        rows = [e for e in flat if e["task"] == end["task"]]
        positions = {e["id"]: i for i, e in enumerate(rows)}
        program = []
        for e in rows:
            links = {field: [positions[parent], name] for field, (parent, name) in e["sources"].items()}
            program.append({"operation": e["operation"], "kind": e["kind"], "fields": sorted(e["fields"]),
                            "parents": sorted({i for i, _ in links.values()}), "bindings": links})
        programs.append(program)
    return programs


def choose(programs, arm, goal, features, budget):
    """Return one reusable complete template within budget, or defer to live discovery."""
    if arm == "none":
        return None, 0, "no_library"
    recent = []
    for p in reversed(programs):
        if p not in recent:
            recent.append(p)
    if arm == "recent_text":
        visible = []
        for p in recent:
            if len(encode(visible + [p])) > budget:
                break
            visible.append(p)
    else:
        visible = recent
    eligible = [p for p in visible if OPS[p[1]["operation"]]["needs"] in features and
                goal in ("auto", OPS[p[1]["operation"]]["goal"])]
    # A missing requested goal always needs the current tool catalog; historical
    # successes alone cannot rule out another applicable operation.
    complete = len(eligible) == 1 and goal != "auto"
    choice = eligible[0] if complete else None
    packet = visible if arm == "recent_text" else ([choice] if choice else [])
    size = len(encode(packet))
    if size > budget:
        return None, 0, "budget"
    if choice:
        for i, step in enumerate(choice):
            required = {"object", "column", "revision"} if step["operation"] != "bind_input" else set()
            if step["operation"] == "publish_ticket":
                required.add("value")
            links = step["bindings"]
            if not required.issubset(links) or any(
                    parent < 0 or parent >= i or source not in choice[parent]["fields"]
                    for parent, source in links.values()):
                return None, size, "incomplete_bindings"
    reason = "selected" if choice else ("ambiguous" if goal == "auto" or len(eligible) > 1 else "no_match")
    return choice, size, reason


def evaluate(graph, text, arm, budget):
    programs = induce(graph if arm.startswith("graph") else text, arm)
    rows, expected_table, stable_ids = [], {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        world = World(Path(tmp), [obj for obj in OBJECTS if obj.startswith("n")])
        db = world.tools.db
        try:
            for step, (ws, name, goal, col) in enumerate(REQUESTS, 1):
                if step == 8:
                    (world.root / "n1" / "tests.json").write_text("[[3,7],[0,5]]", encoding="utf-8")
                world.tools.counts = {}
                writes_before = db.execute("SELECT count(*) FROM writes").fetchone()[0]
                decision, delivered, reused, selected, rebound = "unresolved", 0, False, None, {}
                try:
                    obj = world.resolve(ws, name)
                    feats = world.inspect(obj)
                    program, delivered, decision = choose(programs, arm, goal, feats, budget)
                    reused = program is not None
                    if program is None:
                        program = world.cold(goal, feats)
                    selected = program[1]["operation"]
                    outputs = world.execute(program, obj, col)
                    rebound = outputs[0]
                    status = "published"
                except Blocked as error:
                    status = str(error)
                key, gold_value, writes = GOLD[step - 1]
                if gold_value is not None:
                    expected_table[key] = gold_value
                actual = dict(db.execute("SELECT object,value FROM ticket ORDER BY object"))
                ids = dict(db.execute("SELECT object,id FROM ticket"))
                for key_id, ticket in ids.items():
                    stable_ids.setdefault(key_id, ticket)
                write_count = db.execute("SELECT count(*) FROM writes").fetchone()[0] - writes_before
                ok = (actual == expected_table and ids == stable_ids and write_count == writes and
                      status == ("published" if gold_value is not None else key))
                rows.append({"step": step, "input": [ws, name, goal, col], "retrieval": decision,
                             "reused": reused, "selected_operation": selected, "bound": rebound,
                             "status": status, "passed": ok, "writes": write_count,
                             "delivery_bytes": delivered, "calls": dict(world.tools.counts)})
        finally:
            db.close()
    counts = {k: sum(r["calls"].get(k, 0) for r in rows) for k in
              ("resolve", "inspect", "catalog_lookup", "bind_input", "sum_column", "measure_coverage",
               "count_rows", "ticket_search", "create_ticket", "update_ticket")}
    return {"arm": arm, "budget_bytes": budget, "passed": sum(r["passed"] for r in rows),
            "completed_by_template": sum(r["reused"] and r["status"] == "published" for r in rows),
            "reads_of_tool_catalog": counts["catalog_lookup"], "tool_calls": sum(counts.values()),
            "delivery_bytes": sum(r["delivery_bytes"] for r in rows), "counts": counts, "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE / "results.json")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        world = World(Path(tmp), [obj for obj in OBJECTS if obj.startswith("s")])
        try:
            graph, text = train(world)
        finally:
            world.tools.db.close()
    graph_plans = induce(graph, "graph")
    if graph_plans != induce(text, "indexed_text"):
        raise RuntimeError("Strong text and graph must expose identical procedural information")
    with tempfile.TemporaryDirectory() as tmp:
        world = World(Path(tmp), [obj for obj in OBJECTS if obj.startswith("s")])
        try:
            (world.root / "s0/data.csv").write_text("old_units\n9999\n", encoding="utf-8")
            (world.root / "s1/tests.json").write_text("[[3,7],[0,5]]", encoding="utf-8")
            changed, _ = train(world)
        finally:
            world.tools.db.close()
    if graph == changed or induce(changed, "graph") != graph_plans:
        raise RuntimeError("Expected changed training results and identical procedural templates")
    if any(old in encode(graph_plans) for old in (b"old_units", b"old_hours", b"history-", b"60.00", b'"s0"')):
        raise RuntimeError("Learned workflows retain a source value or object")
    runs = [evaluate(graph, text, arm, budget) for arm in ("none", "recent_text", "indexed_text", "graph", "graph_drop_binding")
            for budget in ((0,) if arm == "none" else (768, 1536))]
    report = {"mode": "local_company_style_workflow_transfer", "training_objects": ["s0", "s1", "s2", "s3"],
              "test_objects": ["n0", "n1", "n2", "n3", "n4"], "programs": graph_plans,
              "training_observations": json.loads(text),
              "changed_training_values_same_templates": True,
              "unique_templates": len({encode(p) for p in graph_plans}), "runs": runs}
    args.output.write_bytes((json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode())
    for r in runs:
        print(*(r[k] for k in ("arm", "budget_bytes", "passed", "completed_by_template",
                               "reads_of_tool_catalog", "tool_calls", "delivery_bytes")))
    if any(r["passed"] != len(GOLD) for r in runs):
        raise SystemExit("A held-out state or unresolved decision differed from the independent scorer")


if __name__ == "__main__":
    main()
