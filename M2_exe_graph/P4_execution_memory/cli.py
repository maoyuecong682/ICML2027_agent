"""Build an execution-memory checkpoint, then inspect or query it in a new process."""

import argparse
import json
from pathlib import Path
import sys

M2 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M2))
from P1_trace_graph.trace_graph import build_graph
from P4_execution_memory.import_trace import from_graph
from P4_execution_memory.memory import ExecutionMemory


def from_jsonl(path):
    memory = ExecutionMemory()
    ids = {}
    with path.open(encoding="utf-8-sig") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                if not isinstance(event, dict):
                    raise ValueError("Expected a JSON event object")
                alias = event.pop("id", f"e{len(memory) + 1}")
                if not isinstance(alias, str) or not alias or alias in ids:
                    raise ValueError("Duplicate or invalid input event ID")
                if "parents" in event:
                    if not isinstance(event["parents"], list):
                        raise ValueError("Expected an array of parent IDs")
                    event["parents"] = [ids[parent] for parent in event["parents"]]
                if "bindings" in event:
                    if not isinstance(event["bindings"], dict):
                        raise ValueError("Expected a binding map")
                    resolved = {}
                    for field, pair in event["bindings"].items():
                        if not isinstance(pair, list) or len(pair) != 2:
                            raise ValueError("Expected [source ID, field] for a binding")
                        resolved[field] = [ids[pair[0]], pair[1]]
                    event["bindings"] = resolved
                event.setdefault("source", {"event": alias, "line": line_number})
                ids[alias] = memory.record(**event)
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError(f"{path.name}, line {line_number}: {exc}") from exc
    return memory


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="command", required=True)
    make = sub.add_parser("build", help="Build a disk checkpoint from an archive or JSONL events")
    inputs = make.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--trace", type=Path, help="Raw M1 .exec.json or a P1 graph JSON")
    inputs.add_argument("--jsonl", type=Path, help="One normalized tool event per line")
    make.add_argument("--through", help="Inclusive event ID for a raw M1 trace")
    make.add_argument("--output", type=Path, required=True)
    for name in ("inspect", "lookup", "receipt", "workflow", "slice"):
        command = sub.add_parser(name)
        command.add_argument("snapshot", type=Path)
        if name == "lookup":
            command.add_argument("subject")
            command.add_argument("version")
            command.add_argument("fields", nargs="+")
            command.add_argument("--actor")
            command.add_argument("--current", nargs=2, metavar=("OBJECT", "VERSION"), action="append")
        if name == "receipt":
            command.add_argument("key")
        if name in ("lookup", "receipt"):
            command.add_argument("--max-bytes", type=int)
        if name == "workflow":
            command.add_argument("task")
        if name == "slice":
            targets = command.add_mutually_exclusive_group(required=True)
            targets.add_argument("--target", action="append", help="Repeatable internal event ID")
            targets.add_argument("--task")
            command.add_argument("--output", type=Path, required=True)
    return root


def save(memory, path, source):
    if path.resolve() == source.resolve():
        raise ValueError("Use a different path for the output checkpoint")
    memory.save(path)
    return {"snapshot": str(path), "events": len(memory), "bytes": path.stat().st_size}


def run(options):
    if options.command == "build":
        if options.trace:
            trace = json.loads(options.trace.read_text(encoding="utf-8-sig"))
            if "viewer" in trace and "through" in trace:
                if options.through:
                    raise ValueError("A P1 graph is already cut; use --through with the original trace")
                graph = trace
            else:
                graph = build_graph(trace, through=options.through)
            memory, _ = from_graph(graph)
        else:
            if options.through:
                raise ValueError("--through applies to raw M1 traces only")
            memory = from_jsonl(options.jsonl)
        return save(memory, options.output, options.trace or options.jsonl)
    memory = ExecutionMemory.load(options.snapshot)
    if options.command == "slice":
        result = (memory.simplify(options.target) if options.target else memory.task_slice(options.task))
        return save(result, options.output, options.snapshot)
    if options.command == "workflow":
        return memory.workflow_template(options.task)
    if options.command == "inspect":
        return memory.events()
    if options.max_bytes is not None and options.max_bytes < 0:
        raise ValueError("A byte budget must be nonnegative")
    if options.command == "receipt":
        return {"status": memory.write_status(options.key),
                "fields": memory.receipt(options.key, max_bytes=options.max_bytes)}
    return memory.lookup(options.subject, options.version, options.fields, actor=options.actor,
                         current_versions=dict(options.current or []), max_bytes=options.max_bytes)


def main():
    command = parser()
    args = command.parse_args()
    try:
        result = run(args)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        command.exit(2, f"error: {exc}\n")
    print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
