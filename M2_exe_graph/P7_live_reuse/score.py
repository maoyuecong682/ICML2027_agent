"""Rescore saved calls, including write-boundary intervention on identical model outputs."""
import hashlib
import json
from pathlib import Path

from run import FIELDS, context, prompt, restore, scenario, validate_write, wire

HERE = Path(__file__).resolve().parent


def summarize(path, seeds):
    report = json.loads(path.read_text(encoding="utf8"))
    assert not report["errors"]
    expected_trials = {(s,c,a) for s in seeds for c in ("unchanged","amended","no_payment")
                       for a in ("full","recent","graph")}
    assert len(report["trials"]) == len(expected_trials)
    totals, failures = {}, []
    for row in report["trials"]:
        seed, cond, arm = (row[k] for k in ("seed","condition","arm"))
        expected_trials.remove((seed,cond,arm))
        records, subject, current, paid, gold = scenario(seed,cond)
        memory = restore(records)
        payload = context(records,memory,arm,subject,current["rev"])
        assert prompt(subject,current["rev"],payload) == row["input"]
        assert row["request_sha256"] == hashlib.sha256((report["system"]+"\n"+row["input"]).encode()).hexdigest()
        assert all(v["observation"] == (current if v["action"]=="read_invoice" else {"posted":paid})
                   for v in row["tool_reads"] if v["action"] in ("read_invoice","read_ledger"))
        assert gold == row["expected"]
        original = json.loads(row["turns"][-1]["output"])
        checked = validate_write(original,subject)
        expected_write = checked if report.get("validate_write") else original
        assert row["audit_writes"] == [expected_write]
        raw_pass = all(original.get(k,object())==v for k,v in gold.items())
        passed = all(expected_write.get(k,object())==v for k,v in gold.items())
        checked_pass = checked is not None and all(checked.get(k,object())==v for k,v in gold.items())
        assert passed == row["passed"]
        t = totals.setdefault(arm,dict(trials=0,raw_pass=0,passed=0,checked_pass=0,reads=0,tokens=0,
                                        memory_bytes=0))
        t["trials"] += 1
        t["raw_pass"] += raw_pass
        t["passed"] += passed
        t["checked_pass"] += checked_pass
        t["reads"] += len(row["tool_reads"])
        t["tokens"] += sum(k["prompt_tokens"]+k["completion_tokens"] for k in row["turns"])
        t["memory_bytes"] += row["memory_bytes"]
        if not raw_pass:
            failures.append({"seed":seed,"condition":cond,"arm":arm,"model_write":original,
                             "reference":gold,"checked_write":checked})
    assert not expected_trials
    # Changing a source value and its status together is beyond a write-consistency check.
    wrong = {**gold, "current_account":"unobserved"}
    assert validate_write(wrong, subject)["current_account"] != current["account"]
    return {"totals":totals,"raw_errors":failures}


if __name__=="__main__":
    for name,seeds in (("results",[23,71]),("holdout",[97,113])):
        print(name, wire(summarize(HERE/(name+".json"),seeds)))
