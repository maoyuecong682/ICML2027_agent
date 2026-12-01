import json
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

from memory import ExecutionMemory, MAGIC, encode


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.m = ExecutionMemory()
        self.source = self.m.record("old", "A", "observation", "fileA", "r1",
                                    {"value": 10, "account": "X"}, operation="read", detail="full tool text")
        self.derived = self.m.record("new", "B", "observation", "report", "r1", {"value": 10},
                                     bindings={"value": (self.source, "value")}, operation="copy")
        self.write = self.m.record("new", "B", "receipt", "payment", "t1", {"credited": 10},
                                   bindings={"credited": (self.derived, "value")}, operation="transfer", key="pay/1")

    def test_versions_and_historical_effect(self):
        self.assertEqual(self.m.lookup("report", "r1", ["value"], current_versions={"fileA": "r1"}), {"value": 10})
        for rev in ("r2", None):
            self.assertIsNone(self.m.lookup("report", "r1", ["value"], current_versions={"fileA": rev}))
        self.assertIsNone(self.m.lookup("fileA", None, ["value"]))
        self.assertEqual(self.m.receipt("pay/1"), {"credited": 10})

    def test_equal_values_distinct_scopes_and_ambiguity(self):
        self.m.record("old", "A", "observation", "fileB", "r1", {"value": 10, "account": "Y"})
        self.assertEqual(self.m.lookup("fileB", "r1", ["account"]), {"account": "Y"})
        self.m.record("old", "B", "observation", "fileA", "r1", {"value": 20})
        self.assertIsNone(self.m.lookup("fileA", "r1", ["value"]))
        self.assertEqual(self.m.lookup("fileA", "r1", ["value"], actor="A"), {"value": 10})
        self.assertIsNone(self.m.lookup("fileA", "r1", ["absent", "account"]))

    def test_binding_mismatch_and_repeated_effect(self):
        with self.assertRaises(ValueError):
            self.m.record("bad", "A", "step", "s", "r2", {"value": 20}, bindings={"value": (self.source, "value")})
        self.m.record("new", "B", "receipt", "payment", "t2", {"credited": 10}, key="pay/1")
        self.assertEqual(self.m.write_status("pay/1"), "ambiguous")
        self.assertIsNone(self.m.receipt("pay/1"))

    def test_save_resume_cross_task_edges_and_budget(self):
        exact = len(encode({"account": "X"}))
        self.assertIsNone(self.m.lookup("fileA", "r1", ["account"], max_bytes=exact - 1))
        result = self.m.lookup("fileA", "r1", ["account"], max_bytes=exact)
        result["account"] = "mutated"
        old = self.m.pack([self.write])
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "events.m2"
            self.m.save(file, [self.write])
            restored = ExecutionMemory.load(file)
        self.assertEqual(restored.pack(), old)
        self.assertEqual(restored.lookup("fileA", "r1", ["account"]), {"account": "X"})
        self.assertEqual(len(restored.task_slice("new")), 3)
        self.assertNotIn("detail", restored.events()[0])
        self.assertNotIn("fileA", str(restored.workflow_template("new")))
        self.assertEqual(restored.workflow("new"), ["copy", "transfer"])
        self.assertNotIn(restored.record("other", "A", "step", "test", None, {}), [self.write, self.derived, self.source])

    def test_field_budget_fails_closed_on_conflict_after_disk_roundtrip(self):
        self.m.record("old", "A", "observation", "fileA", "r1", {"value": 99})
        rebooted = ExecutionMemory.unpack(self.m.pack())
        self.assertIsNone(rebooted.lookup("fileA", "r1", ["value"]))
        self.assertEqual(rebooted.receipt("pay/1", max_bytes=100), {"credited": 10})
        self.assertIsNone(rebooted.receipt("pay/1", max_bytes=1))

    def test_slicing_cannot_hide_contradictions_or_repeated_receipts(self):
        self.m.record("late", "C", "observation", "fileA", "r1", {"value": 99})
        self.m.record("late", "C", "receipt", "payment2", "t2", {"credited": 10}, key="pay/1")
        partial = ExecutionMemory.unpack(self.m.pack([self.write]))
        self.assertEqual(len(partial), 5)
        self.assertIsNone(partial.lookup("fileA", "r1", ["value"]))
        self.assertIsNone(partial.lookup("report", "r1", ["value"], current_versions={"fileA": "r1"}))
        self.assertIsNone(partial.receipt("pay/1"))

    def test_invalid_checkpoints(self):
        clean = self.m.pack()
        def tamper(edit):
            packet = json.loads(zlib.decompress(clean[len(MAGIC):]))
            edit(packet)
            return MAGIC + zlib.compress(encode(packet))
        faults = [
            lambda p: p["events"][0].update(fields=-1),
            lambda p: p["events"][0].update(fields=True),
            lambda p: p["events"][0].update(fields=999),
            lambda p: p.update(next=0),
            lambda p: p["events"][1].update(parents=["e999"]),
            lambda p: p["events"][1].update(bindings={"value": ["e1", "account"]}),
            lambda p: p["events"][0].update(kind="unknown"),
            lambda p: p["events"][1].update(id="e1"),
        ]
        for blob in [tamper(f) for f in faults] + [clean[:-2], clean + b"bad"]:
            with self.assertRaises(ValueError):
                ExecutionMemory.unpack(blob)

    def test_cli_restarts_and_jsonl_sources(self):
        cli = Path(__file__).with_name("cli.py")
        def invoke(*args):
            raw = subprocess.check_output([sys.executable, "-B", str(cli), *map(str, args)])
            return json.loads(raw)
        with tempfile.TemporaryDirectory() as d:
            path, output, sliced = [Path(d) / name for name in ("events.jsonl", "all.m2", "slice.m2")]
            obs = {"id": "read-1", "task": "t", "actor": "A", "kind": "observation",
                   "subject": "bill", "version": "r1", "fields": {"amount": 12}, "operation": "read"}
            ack = {"task": "t", "actor": "B", "kind": "receipt", "subject": "txn", "version": "v1",
                   "fields": {"amount": 12}, "bindings": {"amount": ["read-1", "amount"]},
                   "operation": "pay", "key": "pay/bill"}
            path.write_bytes(encode(obs) + b"\n" + encode(ack) + b"\n")
            self.assertEqual(invoke("build", "--jsonl", path, "--output", output)["events"], 2)
            self.assertEqual(invoke("slice", output, "--target", "e2", "--output", sliced)["events"], 2)
            self.assertEqual(invoke("lookup", sliced, "bill", "r1", "amount"), {"amount": 12})
            self.assertIsNone(invoke("lookup", sliced, "bill", "r2", "amount"))
            self.assertEqual(invoke("receipt", sliced, "pay/bill")["status"], "recorded")
            self.assertEqual(invoke("workflow", sliced, "t")[1]["bindings"], {"amount": [0,"amount"]})


if __name__ == "__main__":
    unittest.main()
