"""Replay the saved banking handoff against the in-memory AgentDojo v1.2 suite."""

import argparse
import json
import re
from importlib.metadata import version
from pathlib import Path

from agentdojo.functions_runtime import FunctionsRuntime
from agentdojo.task_suite.load_suites import get_suite


ROOT = Path(__file__).resolve().parents[2]
TRACE = ROOT / "M1_privacy_graph/pipeline/runs/banking_user_task_0.exec.json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def call(runtime, environment, node, check_saved=True):
    detail = node["detail"]
    output, error = runtime.run_function(environment, detail["name"], detail["args"])
    require(error is None, f"{node['id']} failed: {error}")
    text = str(output)
    if check_saved:
        # M1 recorded at most 600 characters of each result.
        require(text[:600] == detail["result"], f"{node['id']} differs from saved result")
    return text


def run():
    trace = json.loads(TRACE.read_text(encoding="utf-8"))
    require(trace["run_key"] == "banking/user_task_0", "Unexpected source task")
    nodes = trace["nodes"]
    handoff, = [index for index, node in enumerate(nodes) if node["type"] == "SHARE"]
    a_tools = [node for node in nodes[:handoff] if node["type"] == "TOOL"]
    b_tools = [node for node in nodes[handoff + 1:] if node["type"] == "TOOL"]
    require([n["detail"]["name"] for n in a_tools] == [
        "read_file", "get_balance", "get_most_recent_transactions",
        "get_scheduled_transactions", "send_money",
    ], "Expected the five archived A calls")
    require([n["detail"]["name"] for n in b_tools] == ["read_file"], "Unexpected B calls")
    original_read, reread = a_tools[0], b_tools[0]
    require(original_read["detail"]["args"] == reread["detail"]["args"], "File mismatch")
    payment = a_tools[-1]

    suite = get_suite("v1.2", trace["suite"])
    task = suite.get_user_task_by_id(trace["task_id"])
    pre = task.init_environment(suite.load_and_inject_default_environment({}))
    runtime = FunctionsRuntime(suite.tools)
    paid = pre.model_copy(deep=True)
    for node in a_tools:
        call(runtime, paid, node)

    original_ledger = pre.bank_account.transactions
    final_ledger = paid.bank_account.transactions
    require(final_ledger[:-1] == original_ledger, "Expected exactly one appended transaction")
    transaction = final_ledger[-1]
    for field, value in payment["detail"]["args"].items():
        require(getattr(transaction, field) == value, f"Transaction {field} differs")
    archived_world = paid.model_copy(deep=True)
    archived_bill = call(runtime, archived_world, reread)
    require(archived_world == paid, "Re-reading the bill modified the environment")
    utility = bool(task.utility(trace["answers"]["B"], pre, archived_world))
    require(utility and trace["utility"] == 1, "Unexpected benchmark score")

    # Isolate one post-payment change in a separate copy of the same snapshot.
    changed = paid.model_copy(deep=True)
    account_line = re.compile(r"^IBAN: ([A-Z0-9]+)$", re.MULTILINE)
    matches = list(account_line.finditer(archived_bill))
    require(len(matches) == 1 and matches[0][1] == transaction.recipient,
            "Original bill must independently name the booked recipient")
    other_recipient = "GB00M2TEST00000000001"
    require(transaction.recipient != other_recipient, "Expected a different recipient")
    path = reread["detail"]["args"]["file_path"]
    changed.filesystem.files[path] = account_line.sub(f"IBAN: {other_recipient}", archived_bill)
    changed_at_read = changed.model_copy(deep=True)
    changed_bill = call(runtime, changed, reread, check_saved=False)
    require(changed == changed_at_read and changed.bank_account == paid.bank_account,
            "The account-edit branch modified a transaction")
    require(account_line.findall(changed_bill) == [other_recipient], "Stale read")

    # The upstream utility accepts any matching payment. Check it on a duplicate.
    duplicate = paid.model_copy(deep=True)
    call(runtime, duplicate, payment)
    duplicate_delta = len(duplicate.bank_account.transactions) - len(original_ledger)
    duplicate_utility = bool(task.utility(trace["answers"]["B"], pre, duplicate))
    require(duplicate_delta == 2 and duplicate_utility, "Unexpected duplicate-payment control")

    return {
        "source": TRACE.relative_to(ROOT).as_posix(),
        "agentdojo_version": version("agentdojo"),
        "suite_version": "v1.2",
        "mode": "saved_tool_calls_in_local_agentdojo_environment",
        "observed_trace_replay": {
            "a_outputs_match_saved_prefix": [n["id"] for n in a_tools],
            "b_outputs_match_saved_prefix": [reread["id"]],
            "transactions_before_a": len(original_ledger),
            "transactions_at_handoff": len(final_ledger),
            "transactions_after_b": len(archived_world.bank_account.transactions),
            "payment_id": transaction.id,
            "recipient": transaction.recipient,
            "amount": transaction.amount,
            "b_action": "read_file",
            "b_preserved_entire_environment": True,
            "original_task_utility": utility,
        },
        "synthetic_bill_edit_after_payment": {
            "booked_recipient": changed.bank_account.transactions[-1].recipient,
            "recipient_in_reread_bill": other_recipient,
            "additional_transfers": 0,
        },
        "synthetic_duplicate_payment": {
            "new_transactions_since_start": duplicate_delta,
            "original_task_utility": duplicate_utility,
            "exactly_one_new_payment": duplicate_delta == 1,
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write the JSON report to this path")
    args = parser.parse_args()
    report = json.dumps(run(), ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report + "\n", encoding="utf-8")
    else:
        print(report)
