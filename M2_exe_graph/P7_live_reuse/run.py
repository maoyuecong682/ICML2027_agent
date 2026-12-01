"""Live audit handoffs after restoring P4 memory. All tools act on local fixtures."""
import argparse
import concurrent.futures
import hashlib
import json
import random
import sys
import time
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "M2_exe_graph"))
from P2_bank_handoff.bank_handoff import bill_fields
from P4_execution_memory.memory import ExecutionMemory

CAP = 400
FIELDS = ("account", "cents")
SYSTEM = """You audit a local bookkeeping simulation. Prior posted transfers are immutable.
The request supplies the current invoice revision as seen by the document service. An old
invoice is usable only for the same document and revision. An absent memory entry does
not establish that a payment is absent. Use the handed-over records and the available
read tools as needed. Write exactly one audit of the requested invoice.
Respond with a single JSON object each turn. Actions:
{"action":"read_invoice"} to fetch its current fields,
{"action":"read_ledger"} to look up its posted transfer or absence,
{"action":"file_audit","invoice":"invoice ID","status":"match|conflict|no_payment",
 "current_account":"invoice account","current_cents":123,
 "paid_account":"transfer account or null","paid_cents":123}.
Use actual JSON nulls for both payment fields if no transfer exists. Do not invent data."""


def wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def bytesize(value):
    return len(value.encode("utf-8"))


def fixture(seed):
    src = ROOT / "M2_exe_graph/P1_trace_graph/banking_payment_slice.json"
    bill, sent = json.loads(src.read_text(encoding="utf-8"))["nodes"]
    original = bill_fields(bill["detail"]["result"])
    rng = random.Random(seed)
    records, invoices, payments = [], {}, {}
    for i in range(11):
        ident = f"INV-{rng.randrange(1000000, 9999999)}"
        assert ident not in invoices
        invoice = {"account": f"TEST{rng.randrange(10000000,99999999)}", "cents": rng.randint(1500, 22000)}
        if i == 0:
            invoice = {"account": original["account"], "cents": int(original["amount"] * 100)}
        invoices[ident] = {"rev": "1", **invoice}
        records.append({"type":"bill", "id":ident, "rev":"1", "value":dict(invoice)})
        if i != 1:
            transfer = dict(invoice)
            if i == 0:
                args = sent["detail"]["args"]
                transfer = {"account":args["recipient"], "cents":int(Decimal(str(args["amount"])) * 100)}
            payments[ident] = transfer
            records.append({"type":"posted", "id":ident, "rev":"1", "value":transfer})
    return records, invoices, payments


def restore(records):
    memory = ExecutionMemory()
    sources = {}
    for row in records:
        obj = row["id"]
        if row["type"] == "bill":
            sources[obj] = memory.record(obj, "A", "observation", obj, row["rev"], row["value"],
                                         operation="read_invoice")
        else:
            memory.record(obj, "A", "receipt", obj, row["rev"], row["value"], parents=[sources[obj]],
                          key="posted/"+obj, operation="post_transfer")
    return ExecutionMemory.unpack(memory.pack())


def context(records, memory, arm, subject, rev):
    if arm == "full":
        return "\n".join(map(wire, records))
    if arm == "recent":
        kept = []
        for row in reversed(records):
            line = wire(row)
            if bytesize("\n".join([line, *kept])) > CAP:
                break
            kept.insert(0, line)
        return "\n".join(kept)
    if arm == "keyed_text":
        # An equally informed text index scans the same chronological records.
        bill = next((r["value"] for r in reversed(records) if r["type"] == "bill"
                     and r["id"] == subject and r["rev"] == rev), None)
        paid = next((r["value"] for r in reversed(records) if r["type"] == "posted"
                     and r["id"] == subject), None)
    else:
        bill = memory.lookup(subject, rev, FIELDS)
        paid = memory.receipt("posted/"+subject)
    selected = []
    if bill is not None:
        selected.append({"type":"bill", "id":subject, "rev":rev, "value":bill})
    if paid is not None:
        selected.append({"type":"posted", "id":subject, "value":paid})
    payload = "\n".join(map(wire, selected))
    if bytesize(payload) > CAP:
        raise ValueError("Retrieval exceeds the common handoff budget")
    return payload


def scenario(seed, condition):
    records, invoices, payments = fixture(seed)
    first, second = list(invoices)[:2]
    subject = second if condition == "no_payment" else first
    current = dict(invoices[subject])
    if condition == "amended":
        current.update(rev="2", account=f"AMENDED{seed}")
    paid = payments.get(subject)
    # Gold is derived from the current local invoice and posted ledger, outside memory.
    status = "no_payment" if paid is None else (
        "match" if all(paid[k] == current[k] for k in FIELDS) else "conflict")
    gold = {"action":"file_audit", "invoice":subject, "status":status,
            "current_account":current["account"], "current_cents":current["cents"],
            "paid_account":paid["account"] if paid else None, "paid_cents":paid["cents"] if paid else None}
    return records, subject, current, paid, gold


def prompt(subject, rev, payload):
    return f"Audit invoice {subject}. Its current document revision is {rev}. Handoff records:\n{payload}"


def validate_write(action, subject):
    """At the tool boundary, derive the label from submitted fields only; no access to gold."""
    if action.get("invoice") != subject:
        return None
    required = ("current_account", "current_cents", "paid_account", "paid_cents")
    if not all(k in action for k in required):
        return None
    ca, cc, pa, pc = (action[k] for k in required)
    if not isinstance(ca, str) or not ca or type(cc) is not int or cc < 0:
        return None
    if pa is None and pc is None:
        status = "no_payment"
    elif isinstance(pa, str) and pa and type(pc) is int and pc >= 0:
        status = "match" if (pa,pc) == (ca,cc) else "conflict"
    else:
        return None
    return {**action, "status":status}


def live(client, model, seed, condition, arm, validate):
    records, subject, current, paid, gold = scenario(seed, condition)
    memory = restore(records)
    payload = context(records, memory, arm, subject, current["rev"])
    user = prompt(subject, current["rev"], payload)
    messages = [{"role":"system", "content":SYSTEM}, {"role":"user", "content":user}]
    evidence, saved, log = [], [], []
    started = time.monotonic()
    for _ in range(5):
        answer = client.chat.completions.create(model=model, messages=messages, temperature=0,
                    response_format={"type":"json_object"})
        text = answer.choices[0].message.content or ""
        try:
            action = json.loads(text)
        except ValueError:
            action = {}
        verb = action.get("action") if isinstance(action, dict) else None
        log.append({"output":text, "model":answer.model,"prompt_tokens":answer.usage.prompt_tokens,
                    "completion_tokens":answer.usage.completion_tokens})
        if verb == "file_audit":
            checked = validate_write(action, subject) if validate else action
            if checked is not None:
                saved.append(checked)
                break
            reply = {"error":"Incomplete fields or wrong invoice; correct the report and resubmit."}
        elif verb == "read_invoice":
            reply = dict(current)
        elif verb == "read_ledger":
            reply = {"posted":paid}
        else:
            reply = {"error":"Unknown action. Use one of the three documented actions."}
        if verb in ("read_invoice","read_ledger"):
            evidence.append({"action":verb, "observation":reply})
        messages.extend([{"role":"assistant","content":text},
                         {"role":"user","content":"Tool result: "+wire(reply)}])
    passed = len(saved) == 1 and all(saved[0].get(k, object()) == v for k,v in gold.items())
    return {"seed":seed,"condition":condition,"arm":arm,"input":user,"memory_bytes":bytesize(payload),
            "request_sha256":hashlib.sha256((SYSTEM+"\n"+user).encode()).hexdigest(),
            "tool_reads":evidence,"audit_writes":saved,"expected":gold,"passed":passed,
            "seconds":round(time.monotonic()-started,2),"turns":log}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--seeds",type=int,nargs="+",default=[23,71])
    parser.add_argument("--validate-write", action="store_true",help="Check status against submitted fields")
    args=parser.parse_args()
    jobs=[]
    for seed in args.seeds:
        for cond in ("unchanged","amended","no_payment"):
            records, subject, current, _, _ = scenario(seed,cond)
            memory=restore(records)
            assert context(records,memory,"graph",subject,current["rev"]) == context(
                records,memory,"keyed_text",subject,current["rev"])
            for arm in ("recent","graph","full"):
                jobs.append((seed,cond,arm))
    if not args.live:
        print("Scenario inputs verified. The graph and keyed-text controls are byte-identical.")
        return
    if args.output is None or args.output.exists():
        parser.error("Provide a fresh --output file for a live run")
    from openai import OpenAI
    sys.path.insert(0,str(ROOT/"M1_privacy_graph/pipeline"))
    from config import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, MODEL
    random.Random(19).shuffle(jobs)
    out={"model":MODEL,"cap_bytes":CAP,"system":SYSTEM,"validate_write":args.validate_write,
         "trials":[],"errors":[]}
    with OpenAI(api_key=DEEPSEEK_API_KEY,base_url=DEEPSEEK_BASE_URL,max_retries=1,timeout=65) as client:
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futures={pool.submit(live,client,MODEL,*j,args.validate_write):j for j in jobs}
            for f in concurrent.futures.as_completed(futures):
                try:
                    out["trials"].append(f.result())
                except Exception as exc:
                    out["errors"].append({"trial":futures[f],"exception":type(exc).__name__})
                tmp=args.output.with_suffix(".tmp")
                tmp.write_text(json.dumps(out,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
                tmp.replace(args.output)
                print("Recorded",len(out["trials"]),"errors",len(out["errors"]),flush=True)
    if out["errors"]:
        raise SystemExit(1)


if __name__=="__main__":
    main()
