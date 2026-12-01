"""Reproduce the shipped offline experiments and rescore saved model outputs. No API calls."""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

M2 = Path(__file__).resolve().parent
ROOT = M2.parent


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def run(label, *args):
    command = [sys.executable,"-B","-X","utf8",*map(str,args)]
    proc = subprocess.run(command,cwd=ROOT,capture_output=True,encoding="utf8",errors="replace")
    if proc.returncode:
        raise RuntimeError(f"{label} failed ({proc.returncode})\n{proc.stdout}\n{proc.stderr}")
    print(f"PASS  {label}",flush=True)


def equal(label, actual, expected):
    if actual != expected:
        raise ValueError(f"Reproduction differs: {label}")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core-only",action="store_true",help="Skip the two native AgentDojo runs")
    args=parser.parse_args()
    bank=ROOT/"M1_privacy_graph/pipeline/runs/banking_user_task_0.exec.json"
    with tempfile.TemporaryDirectory() as tmp:
        out=Path(tmp)/"out.json"
        def reproduce(stage, script, result, *extra):
            run(stage, M2/stage/script, *extra, "--output",out)
            equal(stage,load(out),load(M2/stage/result))

        reproduce("P1_trace_graph","trace_graph.py","banking_payment_slice.json",
                  bank,"--through","n12","--target","n10")
        reproduce("P2_bank_handoff","bank_handoff.py","handoff_results.json")
        if not args.core_only:
            reproduce("P2_bank_handoff","replay_native.py","native_results.json")
        p3=load(M2/"P3_handoff_model/results.json")["trials"]
        equal("P3 paired trials", {(r["pair"],r["arm"]) for r in p3},
              {(i,a) for i in (1,2,3) for a in ("as_delivered","restore_bill_account")})
        equal("P3 transaction state",sum(r["environment_unchanged"] for r in p3),6)
        run("P4 unit tests","-m","unittest","discover","-s",M2/"P4_execution_memory","-p","test*.py")
        paths=[bank]
        travel=bank.with_name("travel_user_task_0.exec.json")
        if travel.exists():
            paths.append(travel)
        run("P4 stored evidence", M2/"P4_execution_memory/evaluate.py",
            *(arg for p in paths for arg in ("--trace",p)), "--output",out)
        equal("P4 reproducible inputs",load(out),load(M2/"P4_execution_memory/trace_results.json")[:len(paths)])
        if not args.core_only:
            reproduce("P5_longrun","run_chains.py","chain_results.json")
        reproduce("P6_company_reuse","run_company.py","results.json")
        run("P7 replay both model runs and rescore outputs",M2/"P7_live_reuse/score.py")
        reproduce("P8_archive_check","check.py","results.json")
        reproduce("P9_workflow_transfer","transfer.py","results.json")
    print("Offline verification complete.",flush=True)


if __name__=="__main__":
    main()
