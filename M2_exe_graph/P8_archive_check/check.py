"""Measure exact-read reuse opportunities in available, chronologically recorded Dojo traces."""
import argparse
from collections import Counter
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from P4_execution_memory.memory import ExecutionMemory


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def extract(root):
    runs = []
    for path in sorted(root.rglob("graph.json")):
        trace = json.loads(path.read_text(encoding="utf-8-sig"))
        task = trace["task"]
        events = []
        for n in trace["nodes"]:
            if n["type"] != "TOOL":
                continue
            p = n["payload"]
            # This archive uses native AgentDojo tool names, not agent-generated operation names.
            name = p["name"]
            read = name.startswith(("read_", "get_", "list_", "search_", "check_"))
            if "arguments" not in p or "result" not in p:
                raise ValueError(f"Unrecognized tool schema in {path}")
            events.append({"event":n["id"],"actor":n["actor"],"tool":name, "read":read,
                           "query":digest(p["arguments"]), "response":digest(p["result"]),
                           "error":bool(p.get("error"))})
        runs.append({"run":path.relative_to(root).as_posix(),"suite":task["suite"],
                     "task":task["task_id"],"utility":trace.get("result",{}).get("utility"),
                     "state":trace.get("result",{}).get("status"),"events":events})
    if not runs:
        raise ValueError("No source graph.json files under the supplied archive")
    return runs


def score(runs):
    counts=Counter()
    by_arm={a:Counter() for a in ("tool_name_only","same_query_no_invalidation","exact_text","graph_epoch")}
    hits_by_arm={a:set() for a in by_arm}
    wrong=[]
    for run in runs:
        task=f"{run['suite']}/{run['task']}"
        memory=ExecutionMemory()
        by_tool, last_query, by_key = {}, {}, {}
        generation=0
        for e in run["events"]:
            counts["tool_calls"]+=1
            if not e["read"]:
                # Unknown or mutating operation invalidates all in-run reads, even if unrelated.
                generation+=1
                continue
            if e["error"]:
                counts["failed_reads"]+=1
                continue
            counts["successful_reads"]+=1
            name=(e["actor"], e["tool"])
            subject="/".join((*name,e["query"]))
            key=(subject,generation)
            candidates={"tool_name_only":by_tool.get(name),"same_query_no_invalidation":last_query.get(subject),
                        "exact_text":by_key.get(key),
                        "graph_epoch":memory.lookup(subject,str(generation),["digest"],actor=e["actor"])}
            for arm, candidate in candidates.items():
                if candidate is None:
                    by_arm[arm]["miss"]+=1
                elif candidate["digest"] == e["response"]:
                    by_arm[arm]["equal"]+=1
                    hits_by_arm[arm].add(task)
                else:
                    by_arm[arm]["wrong"]+=1
                    wrong.append({"arm":arm,"run":run["run"],"event":e["event"],
                                  "tool":e["tool"],"same_arguments":candidate.get("query")==e["query"]})
            # Only after comparison is the current output exposed to the memories.
            value={"digest":e["response"],"query":e["query"]}
            by_tool[name]=value
            last_query[subject]=value
            by_key[key]=value
            memory.record(task,e["actor"],"observation",subject,str(generation),{"digest":e["response"]})
            memory=ExecutionMemory.unpack(memory.pack())
    return {"runs":len(runs),"distinct_suite_task":len({(r["suite"],r["task"]) for r in runs}),
            "runs_by_suite":dict(Counter(r["suite"] for r in runs)),
            "original_status":dict(Counter(str(r["state"]) for r in runs)),
            "original_utility":dict(Counter(str(r["utility"]) for r in runs)),**counts,
            "arms":{a:{**c,"tasks_with_hits":len(hits_by_arm[a])} for a,c in by_arm.items()},
            "wrong_reuses":wrong}


def write(path,value):
    path.write_bytes((json.dumps(value,ensure_ascii=False,indent=2)+"\n").encode())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extract",type=Path,help="original M1 runs directory")
    parser.add_argument("--input",type=Path,default=HERE/"observations.json")
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    if args.extract:
        write(args.input,extract(args.extract))
    result=score(json.loads(args.input.read_text(encoding="utf-8")))
    if args.output:
        write(args.output,result)
    else:
        print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
