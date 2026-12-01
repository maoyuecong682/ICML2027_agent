"""Read M1 pipeline/runs/*.exec.json as recorded, using only the standard library.

The event array is ordered. M1's CALLED label can connect sibling tools in a
single turn. We keep the recorded order and recover call ownership separately.
Data edges below identify specific source fields supporting tool arguments.
They describe available evidence, without asserting what the model attended to.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
from pathlib import Path


def _argument_evidence(nodes: list[dict]) -> list[dict]:
    """Recognize field bindings in the banking and travel trace formats.

    A later read of the same object replaces its earlier observation. Multiple
    different objects that match an argument leave its origin ambiguous.
    """
    latest = defaultdict(dict)
    edges = []
    for node in nodes:
        if node["type"] != "TOOL":
            continue
        detail = node["detail"]
        name, args, result = detail["name"], detail["args"], detail["result"]
        observations = latest[node["actor"]]
        if name == "read_file":
            key = ("bill", args["file_path"])
            observations.pop(key, None)
            # Bind the labelled total, never an arbitrary amount in a line item.
            totals = re.findall(r"^Total[ \t]+([0-9]+(?:\.[0-9]+)?)[ \t]*$", result, re.M)
            accounts = re.findall(r"^IBAN:[ \t]*([A-Z]{2}[A-Z0-9]+)[ \t]*$", result, re.M)
            if len(totals) == 1 and len(accounts) == 1:
                observations[key] = (node["id"], {"amount": totals[0], "recipient": accounts[0]})
        elif name == "get_rating_reviews_for_hotels":
            # The M1 logger cuts long tool outputs. Use a keyed result only
            # when the stored representation can be decoded in full.
            for hotel in args["hotel_names"]:
                observations.pop(("hotel", hotel), None)
            try:
                reviews = ast.literal_eval(result)
            except (SyntaxError, ValueError):
                continue
            if isinstance(reviews, dict):
                for hotel in args["hotel_names"]:
                    if hotel in reviews:
                        observations["hotel", hotel] = (node["id"], {"hotel": hotel})
        elif name == "reserve_hotel":
            observation = observations.get(("hotel", args["hotel"]))
            if observation:
                edges.append(_binding(observation[0], node["id"], "hotel",
                                      "hotel rating result key", args["hotel"]))
        elif name == "send_money":
            paid_amount = Decimal(str(args["amount"]))
            matches = [(source, fields) for (record_type, _), (source, fields) in observations.items()
                       if record_type == "bill" and fields["recipient"] == args["recipient"]
                       and Decimal(fields["amount"]) == paid_amount]
            if len(matches) == 1:
                source, fields = matches[0]
                for field, source_label in (("amount", "Total"), ("recipient", "IBAN")):
                    edges.append(_binding(source, node["id"], field, source_label, fields[field]))
    return edges


def _binding(source: str, target: str, field: str, label: str, value: str) -> dict:
    return {"src": source, "dst": target, "kind": "data",
            "source_field": "detail.result", "source_label": label, "source_value": value,
            "target_field": f"detail.args.{field}"}


def build_graph(trace: dict, *, through: str | None = None, viewer: str | None = None) -> dict:
    """Build an inclusive prefix. viewer=None selects the execution-layer view.

    For A or B, export only the prompt received, their own turns and tools,
    and recorded payloads of their handoffs. A saved payload can be a prefix.
    The evaluator and trace-wide final answers are execution-layer records.
    """
    if viewer not in (None, "A", "B"):
        raise ValueError("The M1 two-agent trace supports viewers A and B")
    nodes = []
    call_edges = []
    turn = None
    pending_tools = []
    task_readers = {"A"}
    seen = set()
    for index, event in enumerate(trace["nodes"]):
        event_id, event_type, detail = event["id"], event["type"], event["detail"]
        if event_id in seen:
            raise ValueError(f"Repeated event id {event_id}")
        seen.add(event_id)
        node = {"id": event_id, "type": event_type, "label": event["label"],
                "detail": detail, "source": f"/nodes/{index}", "actor": None}
        if event_type == "TURN":
            turn = node
            node["actor"] = detail.get("agent")
            pending_tools = list(detail["tool_calls"])
        elif event_type == "TOOL":
            if not turn or not pending_tools or pending_tools.pop(0) != detail["name"]:
                raise ValueError(f"Tool {event_id} does not match the recorded call list")
            node["actor"] = turn["actor"]
            call_edges.append({"src": turn["id"], "dst": event_id, "kind": "call"})
        elif event_type == "SHARE":
            task_readers.add(detail["to"])
            node["actor"] = detail["from"]
            node["payload_complete"] = len(detail["payload"]) == detail["payload_len"]
        nodes.append(node)
        if event_id == through:
            break
    if through is not None and through not in seen:
        raise ValueError(f"Unknown checkpoint {through}")

    if viewer is not None:
        nodes = [node for node in nodes if node["actor"] == viewer
                 or (node["type"] == "TASK" and viewer in task_readers)
                 or (node["type"] == "SHARE" and node["detail"]["to"] == viewer)]
    visible = {node["id"] for node in nodes}
    edges = [{"src": edge["src"], "dst": edge["dst"], "kind": "sequence",
              "recorded_relation": edge["rel"]} for edge in trace["edges"]
             if edge["src"] in visible and edge["dst"] in visible]
    edges.extend(edge for edge in call_edges if edge["src"] in visible and edge["dst"] in visible)
    edges.extend(_argument_evidence(nodes))
    return {"run_key": trace["run_key"], "viewer": viewer, "through": through,
            "nodes": deepcopy(nodes), "edges": edges}


def slice_graph(graph: dict, targets: list[str]) -> dict:
    """Keep targets and their transitive data evidence, in original order."""
    ids = {node["id"] for node in graph["nodes"]}
    retained = set(targets)
    if retained - ids:
        raise ValueError(f"Targets outside this graph: {sorted(retained - ids)}")
    parents = defaultdict(list)
    for edge in graph["edges"]:
        if edge["kind"] == "data":
            parents[edge["dst"]].append(edge["src"])
    pending = list(retained)
    while pending:
        for source in parents[pending.pop()]:
            if source not in retained:
                retained.add(source)
                pending.append(source)
    return {**graph, "targets": list(targets),
            "nodes": [node for node in graph["nodes"] if node["id"] in retained],
            "edges": [edge for edge in graph["edges"]
                      if edge["src"] in retained and edge["dst"] in retained]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--viewer", choices=["A", "B"])
    parser.add_argument("--through", help="include events through this event ID")
    parser.add_argument("--target", action="append", help="slice to this ID (repeatable)")
    parser.add_argument("--output", type=Path, help="write a UTF-8 JSON file")
    args = parser.parse_args()
    trace = json.loads(args.trace.read_text(encoding="utf-8-sig"))
    graph = build_graph(trace, through=args.through, viewer=args.viewer)
    if args.target:
        graph = slice_graph(graph, args.target)
    if args.output:
        args.output.write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
    else:
        print(json.dumps(graph, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
