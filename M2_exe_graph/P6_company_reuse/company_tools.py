"""Local, disk-backed substitutes for reading artifacts, testing code and updating a ticket."""
import csv
import dis
import hashlib
import json
import sqlite3
import sys
import unittest
from decimal import Decimal
from pathlib import Path


CODE = """def quote(n):
    if n < 0:
        return 0
    if n == 0:
        return 5
    return 7
"""
PATCHED = CODE.replace("    return 7", "    if n > 10:\n        return 8\n    return 7")
HERE = Path(__file__).resolve().parent


def measure_coverage(path, tests):
    scope = {}
    # Both files come exclusively from the fixed experimental fixtures below.
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), scope)
    target = scope["quote"]
    lines = {line for _, line in dis.findlinestarts(target.__code__)
             if line > target.__code__.co_firstlineno}
    visited = set()

    def trace(frame, event, _):
        if frame.f_code is target.__code__:
            if event == "line":
                visited.add(frame.f_lineno)
            return trace
        return None

    previous = sys.gettrace()
    suite = unittest.TestSuite()
    for number, expected in json.loads(tests.read_text(encoding="utf-8")):
        def check(number=number, expected=expected):
            if target(number) != expected:
                raise AssertionError(f"quote({number}) differed")
        suite.addTest(unittest.FunctionTestCase(check))
    try:
        sys.settrace(trace)
        result = suite.run(unittest.TestResult())
    finally:
        sys.settrace(previous)
    if not result.wasSuccessful():
        raise ValueError("Coverage from a failing test suite cannot be reported")
    return format(Decimal(len(visited & lines)) * 100 / len(lines), ".2f")


class Tools:
    def __init__(self, root, manifest):
        self.root = root
        self.db = sqlite3.connect(root / "tickets.sqlite")
        self.db.execute("CREATE TABLE ticket(id INTEGER PRIMARY KEY, object TEXT UNIQUE, value TEXT, revision TEXT)")
        self.db.execute("CREATE TABLE writes(action TEXT, ticket_id INTEGER, object TEXT)")
        for action in ("INSERT", "UPDATE"):
            self.db.execute(f"CREATE TRIGGER log_{action} AFTER {action} ON ticket BEGIN "
                            f"INSERT INTO writes VALUES('{action}', NEW.id, NEW.object); END")
        self.db.execute("CREATE TABLE version(object TEXT PRIMARY KEY, source TEXT, config TEXT)")
        self.columns = {}
        self.counts = {}
        self.manifest = manifest

    def count(self, name):
        self.counts[name] = self.counts.get(name, 0) + 1

    def setup(self, projects):
        for obj in projects:
            folder = self.root / obj
            folder.mkdir()
            if obj.startswith("repo-"):
                (folder / "quote.py").write_text(CODE, encoding="utf-8")
                (folder / "tests.json").write_text("[[3,7]]", encoding="utf-8")
            else:
                name = "finance-create-10k-income-report" if obj == "income" else "finance-r-d-activities"
                record = self.manifest[name]
                self.columns[obj] = record["column"]
                with (folder / "projection.csv").open("w", encoding="utf-8", newline="") as file:
                    writer = csv.writer(file)
                    writer.writerow([record["column"]])
                    writer.writerows([v] for v in record["values"])
            self.db.execute("INSERT INTO version VALUES (?,?,?)", (obj, "s1", "c1"))
        self.db.commit()

    def edit(self, obj, change):
        folder = self.root / obj
        if change in ("patch", "silent_patch"):
            (folder / "quote.py").write_text(PATCHED, encoding="utf-8")
        elif change == "tests":
            (folder / "tests.json").write_text("[[3,7],[0,5]]", encoding="utf-8")
        elif change == "append":
            with (folder / "projection.csv").open("a", encoding="utf-8", newline="") as stream:
                csv.writer(stream).writerow(["13"])
        if change in ("patch", "append"):
            self.db.execute("UPDATE version SET source='s2' WHERE object=?", (obj,))
        elif change == "tests":
            self.db.execute("UPDATE version SET config='c2' WHERE object=?", (obj,))
        self.db.commit()

    def revisions(self, obj, verify_contents=False):
        self.count("revision_read")
        if verify_contents:
            folder = self.root / obj
            paths = ([folder / "quote.py", folder / "tests.json"] if obj.startswith("repo-")
                     else [folder / "projection.csv"])
            versions = []
            for path in paths:
                data = path.read_bytes()
                self.count("hash_file_read")
                self.counts["hash_bytes"] = self.counts.get("hash_bytes", 0) + len(data)
                versions.append(hashlib.sha256(data).hexdigest())
            if len(versions) == 1:
                versions.append(self.columns[obj])
            return tuple(versions)
        return self.db.execute("SELECT source,config FROM version WHERE object=?", (obj,)).fetchone()

    def discover(self, obj):
        self.count("discover")
        folder = self.root / obj
        if (folder / "tests.json").exists():
            return "measure_coverage"
        if (folder / "projection.csv").exists():
            return "sum_column"
        raise ValueError("Unknown source format")

    def measure(self, obj, operation):
        self.count("measure")
        folder = self.root / obj
        if operation == "measure_coverage":
            return measure_coverage(folder / "quote.py", folder / "tests.json")
        if operation == "sum_column":
            with (folder / "projection.csv").open(encoding="utf-8", newline="") as stream:
                return str(sum(int(row[self.columns[obj]]) for row in csv.DictReader(stream)))
        raise ValueError(operation)

    def find_ticket(self, obj, ticket_id):
        if ticket_id is not None:
            self.count("ticket_get")
            row = self.db.execute("SELECT id,value,revision FROM ticket WHERE id=? AND object=?",
                                  (ticket_id, obj)).fetchone()
            if row:
                return row
        self.count("ticket_search")
        return self.db.execute("SELECT id,value,revision FROM ticket WHERE object=?", (obj,)).fetchone()

    def publish(self, obj, old, value, revision):
        if old and old[1:] == (value, revision):
            return old[0], "no_write"
        if old:
            self.db.execute("UPDATE ticket SET value=?,revision=? WHERE id=?", (value, revision, old[0]))
            ticket = old[0]
            action = "update_ticket"
        else:
            ticket = self.db.execute("INSERT INTO ticket(object,value,revision) VALUES (?,?,?)",
                                     (obj, value, revision)).lastrowid
            action = "create_ticket"
        self.count(action)
        self.db.commit()
        return ticket, action
