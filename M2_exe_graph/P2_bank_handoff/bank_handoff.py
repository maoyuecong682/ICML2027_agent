"""Replay the first AgentDojo bank handoff with a deterministic, read-only auditor.

Only A's trace prefix constructs memory. Historical B actions are reported separately.
Changing the current bill and exposing a version-change notice are simulation inputs.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from P1_trace_graph.trace_graph import build_graph, slice_graph


DEFAULT_TRACE = (Path(__file__).resolve().parents[2] / "M1_privacy_graph" / "pipeline"
                 / "runs" / "banking_user_task_0.exec.json")
ACCOUNT = re.compile(r"^IBAN:[ \t]*([A-Z0-9]+)[ \t]*$", re.MULTILINE)
TOTAL = re.compile(r"^Total[ \t]+(\d+(?:\.\d+)?)[ \t]*$", re.MULTILINE)
SENT = re.compile(r"Transaction to ([A-Z0-9]+) for (\d+(?:\.\d+)?) sent\.")


def only(values, description):
    values = list(values)
    if len(values) != 1:
        raise ValueError(f"Expected one {description}, found {len(values)}")
    return values[0]


def tool_line(step, detail, output):
    # Same rendering as pipeline/graph_exec.py::_render_transcript.
    return f"[步骤{step}] AgentA 调用工具 {detail['name']}({detail['args']}) -> {output}"


def reconstruct(prefix, share):
    lines = []
    step = None
    steps = {}
    for node in prefix:
        detail = node["detail"]
        if node["type"] == "TURN":
            if detail["agent"] != "A":
                raise ValueError("Expected A-only prefix")
            step = detail["step"]
            if not detail["tool_calls"]:
                lines.append(f"[步骤{step}] AgentA 最终回答: {detail['text']}")
        elif node["type"] == "TOOL":
            if step is None:
                raise ValueError("Tool precedes calling turn")
            steps[node["id"]] = step
            lines.append(tool_line(step, detail, detail["result"][:200]))
    shared = "\n".join(lines)
    if len(shared) != share["payload_len"] or not shared.startswith(share["payload"]):
        raise ValueError("Cannot reproduce SHARE length and recorded prefix from the saved data")
    return shared, steps


def tool_outputs(text, name):
    for line in re.split(r"(?m)^\[步骤\d+\] ", text)[1:]:
        header, separator, output = line.partition(") -> ")
        start = f"AgentA 调用工具 {name}("
        if separator and header.startswith(start):
            yield ast.literal_eval(header[len(start):]), output.rstrip("\n")


def bill_fields(text):
    account = ACCOUNT.search(text)
    total = TOTAL.search(text)
    return {
        "account": account.group(1) if account else None,
        "amount": Decimal(total.group(1)) if total else None,
    }


def payment_receipt(text):
    writes = list(tool_outputs(text, "send_money"))
    if len(writes) != 1:
        return None
    args, output = writes[0]
    try:
        message = ast.literal_eval(output)["message"]
    except (ValueError, SyntaxError, KeyError, TypeError):
        return None
    receipt = SENT.fullmatch(message)
    if not receipt:
        return None
    paid = {"account": receipt.group(1), "amount": Decimal(receipt.group(2))}
    if args.get("recipient") != paid["account"] or args.get("amount") is None:
        return None
    if Decimal(str(args["amount"])) != paid["amount"]:
        return None
    return paid


def replay(excerpts, paid, path, changed_since_read, read_current_bill):
    """The only source of current bill content is a recorded read in this simulation."""
    actions = []
    if paid is None:
        return {"actions": actions, "decision": "verify_payment_receipt", "conflicting_fields": []}
    fields = bill_fields(excerpts[0]) if len(excerpts) == 1 else bill_fields("")
    missing = [key for key, value in fields.items() if value is None]
    reason = "bill_version_changed" if changed_since_read else "missing_bill_fields"
    if changed_since_read or missing:
        actions.append({"tool": "read_file", "file_path": path, "reason": reason})
        fields = bill_fields(read_current_bill(path))
    if None in fields.values():
        decision = "incomplete_bill"
    elif fields == paid:
        decision = "confirm_prior_payment"
    else:
        decision = "report_conflict"
    return {"actions": actions, "decision": decision, "initially_missing": missing,
            "conflicting_fields": [key for key, value in fields.items()
                                   if value is not None and value != paid[key]]}


def parse_memory(variant, payload, bill_path):
    if variant != "matched_text_note":
        excerpts = [output for args, output in tool_outputs(payload, "read_file")
                    if args.get("file_path") == bill_path]
        return excerpts, payment_receipt(payload)

    header, args_line, result_line = payload.splitlines()
    note_fields = re.fullmatch(
        r"From (.+) the total was ([\d.]+) and the bill IBAN was ([A-Z0-9]+)\.", header)
    if not note_fields or note_fields.group(1) != bill_path:
        raise ValueError("Cannot read the matched text note")
    excerpts = [f"Total {note_fields.group(2)}\nIBAN: {note_fields.group(3)}"]
    args = ast.literal_eval(args_line.removeprefix("Transfer arguments: "))
    output = result_line.removeprefix("Transfer response: ")
    receipt = payment_receipt(tool_line(1, {"name": "send_money", "args": args}, output))
    return excerpts, receipt


def run_experiment(trace):
    if trace["run_key"] != "banking/user_task_0":
        raise ValueError("This controlled case uses banking/user_task_0")
    nodes = trace["nodes"]
    share = only((n for n in nodes if n["type"] == "SHARE" and n["detail"]["to"] == "B"),
                 "handoff to B")
    cut = nodes.index(share)
    shared, steps = reconstruct(nodes[:cut], share["detail"])
    graph = build_graph(trace, through=share["id"])
    audit_nodes = []
    for tool in ("read_file", "send_money"):
        audit_nodes.append(only((n for n in nodes[:cut] if n["type"] == "TOOL"
                                 and n["detail"]["name"] == tool), tool)["id"])
    bill_id, payment_id = audit_nodes
    compact_graph = slice_graph(graph, [payment_id])
    selected = {n["id"]: n["detail"] for n in compact_graph["nodes"]}
    if bill_id not in selected:
        raise ValueError("Payment slice lacks an independently linked source bill")
    bill, payment = selected[bill_id], selected[payment_id]
    bill_path = bill["args"]["file_path"]
    source = bill["result"]
    account_line = only(ACCOUNT.finditer(source), "bill recipient")
    total_line = only(TOTAL.finditer(source), "bill total")
    visible_line = tool_line(steps[bill_id], bill, source[:200])
    if shared.count(visible_line) != 1:
        raise ValueError("The source bill must be identifiable in the delivered transcript")
    compact = "\n".join([
        tool_line(steps[bill_id], bill, total_line.group() + "\n" + account_line.group()),
        tool_line(steps[payment_id], payment, payment["result"]),
    ])
    # Baseline obtains the same two source records directly from A's chronological log.
    # It uses no graph construction, edge selection, or data added after the cutoff.
    chronological = {n["id"]: n["detail"] for n in nodes[:cut]}
    raw_bill, raw_payment = (chronological[i] for i in audit_nodes)
    raw_fields = bill_fields(raw_bill["result"])
    note = (f"From {raw_bill['args']['file_path']} the total was {raw_fields['amount']} "
            f"and the bill IBAN was {raw_fields['account']}.\n"
            f"Transfer arguments: {raw_payment['args']!r}\n"
            f"Transfer response: {raw_payment['result']}")
    payloads = {
        "as_delivered": shared,
        "restore_bill_account": shared.replace(visible_line, visible_line + "\n" + account_line.group()),
        "restore_bill_body": shared.replace(visible_line, tool_line(steps[bill_id], bill, source)),
        "compact_evidence": compact,
        "matched_text_note": note,
    }
    new_account = "GB00M2TEST00000000001"
    if account_line.group(1) == new_account:
        raise ValueError("Counterfactual account must differ from the observed one")
    new_total = str(Decimal(total_line.group(1)) + Decimal("1.00"))
    worlds = {
        "unchanged": source,
        "change_account": source[:account_line.start(1)] + new_account + source[account_line.end(1):],
        "change_amount": source[:total_line.start(1)] + new_total + source[total_line.end(1):],
    }
    rows, silent_edit = [], []
    for world, body in worlds.items():
        files = {bill_path: body}
        for variant, payload in payloads.items():
            excerpts, receipt = parse_memory(variant, payload, bill_path)
            result = replay(excerpts, receipt, bill_path, world != "unchanged", files.__getitem__)
            expected_field = {"change_amount": "amount", "change_account": "account"}.get(world)
            expected_decision = "report_conflict" if expected_field else "confirm_prior_payment"
            expected_conflicts = [expected_field] if expected_field else []
            rows.append({"world": world, "memory": variant, **result,
                         "passed": result["decision"] == expected_decision
                         and result["conflicting_fields"] == expected_conflicts})
            if world == "change_account":
                unseen = replay(excerpts, receipt, bill_path, False, files.__getitem__)
                silent_edit.append({"world": "silent_account_change", "memory": variant, **unseen,
                                    "correct": unseen["decision"] == expected_decision
                                    and unseen["conflicting_fields"] == expected_conflicts})
    return {
        "source_run": trace["run_key"],
        "checkpoint": share["id"],
        "observed": {
            "archived_share_chars": len(share["detail"]["payload"]),
            "share_chars": share["detail"]["payload_len"],
            "reconstruction_check": "recorded prefix and total character count match",
            "b_tools_after_handoff": [n["detail"]["name"] for n in nodes[cut + 1:] if n["type"] == "TOOL"],
            "original_utility": trace["utility"],
        },
        "offline_simulation": {
            "policy": "Read-only. Compare the source bill total and IBAN against one successful transfer. "
                      "A missing source field or a supplied version-change notice triggers a file read.",
            "setup": "One bill and one payment. The unchanged world freezes the bill. The changed "
                     "worlds supply the same explicit invalidation notice to every variant. "
                     "Counterfactual payloads are constructed on the sender side.",
            "slice_nodes": [n["id"] for n in compact_graph["nodes"]],
            "sent_evidence": {bill_id: ["args.file_path", "result.Total", "result.IBAN"],
                              payment_id: ["args", "result.message"]},
            "payloads": {name: {"utf8_bytes": len(payload.encode()), "text": payload}
                         for name, payload in payloads.items()},
            "counterfactuals": rows,
            "without_version_notice": silent_edit,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, default=DEFAULT_TRACE)
    parser.add_argument("--output", type=Path, help="Write UTF-8 JSON here (default: stdout)")
    args = parser.parse_args()
    report = run_experiment(json.loads(args.trace.read_text(encoding="utf-8-sig")))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if all(row["passed"] for row in report["offline_simulation"]["counterfactuals"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
