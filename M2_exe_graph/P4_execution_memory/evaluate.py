"""Build, checkpoint, reboot, and measure the same value/receipt queries before and after compression."""

import argparse
import json
from pathlib import Path
import sys
import zlib

M2 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M2))
from P1_trace_graph.trace_graph import build_graph
from P4_execution_memory.import_trace import from_graph
from P4_execution_memory.memory import ExecutionMemory, encode


def check_queries(reference, candidate, records):
    queries = 0
    for event in records:
        if event["kind"] == "observation":
            args = event["subject"], event["version"], list(event["fields"])
            assert reference.lookup(*args) == candidate.lookup(*args) == event["fields"]
            assert candidate.lookup(event["subject"], "different", args[2]) is None
            assert candidate.lookup(*args, max_bytes=1) is None
            queries += 3
        if event["kind"] == "receipt":
            assert reference.receipt(event["key"]) == candidate.receipt(event["key"]) == event["fields"]
            queries += 1
    return queries


def measure(trace):
    cut = next(n["id"] for n in trace["nodes"] if n["type"] == "SHARE")
    graph = build_graph(trace, through=cut)
    memory, _ = from_graph(graph)
    effects = [e for e in memory.events() if e["kind"] == "receipt"]
    assert len(effects) == 1
    # Full-store comparisons all start from the exact same record stream and use the same JSON encoder.
    raw = encode(memory.events())
    simple = encode(memory.simplify().events())
    packed = memory.pack()
    restored = ExecutionMemory.unpack(packed)
    assert restored.pack() == packed
    queries = check_queries(memory, restored, memory.events())
    targets = [e["id"] for e in effects]
    sliced = memory.simplify(targets)
    sliced_packet = memory.pack(targets)
    partial = ExecutionMemory.unpack(sliced_packet)
    slice_queries = check_queries(memory, partial, sliced.events())
    template = partial.workflow_template(trace["run_key"], targets)
    assert template and any(step["bindings"] for step in template)
    return {
        "run": trace["run_key"], "checkpoint": cut, "source_events": len(graph["nodes"]),
        "tool_events": len(memory), "slice_tool_events": len(sliced),
        "raw_tool_evidence_json_bytes": len(raw), "raw_tool_evidence_zlib6_bytes": len(zlib.compress(raw, 6)),
        "no_tool_text_json_bytes": len(simple), "no_tool_text_zlib6_bytes": len(zlib.compress(simple, 6)),
        "full_snapshot_bytes": len(packed), "effect_slice_json_bytes": len(encode(sliced.events())),
        "effect_slice_snapshot_bytes": len(sliced_packet),
        "restored_full_query_checks": queries, "restored_slice_query_checks": slice_queries,
        "source_events_retained_for_effect": [e["source"]["event"] for e in sliced.events()],
        "variable_free_workflow": template,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", action="append", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    runs = M2.parent / "M1_privacy_graph/pipeline/runs"
    paths = args.trace or [runs / "banking_user_task_0.exec.json"]
    report = [measure(json.loads(p.read_text(encoding="utf-8-sig"))) for p in paths]
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_bytes(text.encode())
    else:
        print(text)


if __name__ == "__main__":
    main()
