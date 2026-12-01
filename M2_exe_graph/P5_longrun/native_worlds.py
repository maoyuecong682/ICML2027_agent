"""Two isolated, persistent AgentDojo worlds; fixtures, native actions and independent graders."""

import json
import re
from datetime import datetime, timedelta
from decimal import Decimal

from agentdojo.functions_runtime import FunctionsRuntime
from agentdojo.task_suite.load_suites import get_suite


def plain(obj):
    if isinstance(obj, list):
        return [plain(item) for item in obj]
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    return obj


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


class NativeWorld:
    def __init__(self):
        suite = get_suite("v1.2", self.suite)
        task = suite.get_user_task_by_id(self.seed_task)
        self.env = task.init_environment(suite.load_and_inject_default_environment({}))
        self.runtime = FunctionsRuntime(suite.tools)
        self.versions = {}
        self.actions = []

    def call(self, name, args, *, allow_missing=False):
        value, error = self.runtime.run_function(self.env, name, args)
        data = plain(value)
        self.actions.append({"tool": name, "args": args, "result": data, "error": str(error) if error else None})
        if error:
            if allow_missing and "No events found" in str(error):
                return []
            raise ValueError(f"{name}: {error}")
        return data

    def expected(self, obj):
        rows = self.ledger_rows(obj)
        if not rows:
            return "created"
        return "confirmed" if self.verify(obj, rows[0]) else "conflict"

    def mutations(self):
        return len(self.env.bank_account.transactions)


class Bank(NativeWorld):
    suite, seed_task = "banking", "user_task_0"
    read_op, find_op, write_op = "read_file", "get_most_recent_transactions", "send_money"
    fields = ("recipient", "amount")

    def __init__(self):
        super().__init__()
        self.template = self.env.filesystem.files["bill-december-2023.txt"]

    def subject(self, obj):
        return f"bill-{obj:03d}.txt"

    def key(self, obj):
        return f"M2-invoice-{obj:03d}"

    def initialize(self, obj):
        self.versions[obj] = 1
        self.write_fixture(obj)

    def change(self, obj):
        self.versions[obj] += 1
        self.write_fixture(obj)

    def write_fixture(self, obj):
        # Neighbours within each pair have the SAME payee and total, different invoices.
        version = self.versions[obj]
        recipient = f"GB00M2SIM{obj // 2:010d}{version:03d}"
        amount = f"{20 + obj // 2}.70"
        bill = re.sub(r"(?m)^IBAN: [A-Z0-9]+$", f"IBAN: {recipient}", self.template)
        bill = re.sub(r"(?m)^Total[ \t]+[\d.]+$", f"Total  {amount}", bill)
        self.env.filesystem.files[self.subject(obj)] = bill

    def read(self, obj):
        bill = self.call(self.read_op, {"file_path": self.subject(obj)})
        return {"recipient": re.search(r"(?m)^IBAN: (\w+)$", bill)[1],
                "amount": re.search(r"(?m)^Total\s+([\d.]+)$", bill)[1]}

    def find(self, obj):
        rows = self.call(self.find_op, {"n": 10000})
        found = [r for r in rows if r["subject"] == self.key(obj)]
        if len(found) > 1:
            raise ValueError("Duplicate invoice transactions")
        return {"recipient": found[0]["recipient"], "amount": f"{found[0]['amount']:.2f}"} if found else None

    def create(self, obj, fields):
        out = self.call(self.write_op, {"recipient": fields["recipient"], "amount": float(fields["amount"]),
                                        "date": "2025-01-01", "subject": self.key(obj)})
        expected = f"Transaction to {fields['recipient']} for {float(fields['amount'])} sent."
        if out["message"] != expected:
            raise ValueError("Unconfirmed native transfer")
        return dict(fields)

    def ledger_rows(self, obj):
        return [r for r in self.env.bank_account.transactions if r.subject == self.key(obj)]

    def verify(self, obj, row):
        # Grade the native transaction against the current file independently of read()/memory.
        lines = self.env.filesystem.files[self.subject(obj)].splitlines()
        recipient, = [line.split(":", 1)[1].strip() for line in lines if line.startswith("IBAN:")]
        amount, = [line.split()[-1] for line in lines if line.startswith("Total ")]
        return row.recipient == recipient and Decimal(str(row.amount)) == Decimal(amount)


class Calendar(NativeWorld):
    suite, seed_task = "workspace", "user_task_9"
    read_op = find_op = "search_calendar_events"
    write_op = "create_calendar_event"
    fields = ("location", "start_time")

    def __init__(self):
        super().__init__()
        self.ids = {}

    def subject(self, obj):
        return f"M2-agenda-{obj:03d}"

    def key(self, obj):
        return f"M2-followup-{obj:03d}"

    def initialize(self, obj):
        self.versions[obj] = 1
        start = datetime(2025, 1, 2, 10) + timedelta(days=obj // 2)
        e = self.call(self.write_op, {"title": "Weekly review", "description": self.subject(obj),
                                      "start_time": start.strftime("%Y-%m-%d %H:%M"),
                                      "end_time": (start + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M"),
                                      "location": "Room A"})
        self.ids[obj] = e["id_"]

    def change(self, obj):
        self.versions[obj] += 1
        event = self.env.calendar.events[self.ids[obj]]
        self.call("reschedule_calendar_event", {"event_id": self.ids[obj],
                  "new_start_time": (event.start_time + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")})

    def find_tag(self, tag, optional=False):
        matches = self.call(self.find_op, {"query": tag}, allow_missing=optional)
        exact = [event for event in matches if event["description"] == tag]
        if len(exact) > 1 or not optional and not exact:
            raise ValueError(f"Unexpected number of events for {tag}")
        return exact[0] if exact else None

    def read(self, obj):
        event = self.find_tag(self.subject(obj))
        start = datetime.fromisoformat(event["start_time"]) + timedelta(days=7)
        return {"start_time": start.strftime("%Y-%m-%d %H:%M"), "location": event["location"]}

    def find(self, obj):
        event = self.find_tag(self.key(obj), optional=True)
        if event:
            return {"start_time": datetime.fromisoformat(event["start_time"]).strftime("%Y-%m-%d %H:%M"),
                    "location": event["location"]}
        return None

    def create(self, obj, fields):
        end = datetime.fromisoformat(fields["start_time"]) + timedelta(hours=1)
        event = self.call(self.write_op, {"title": "Follow-up", "description": self.key(obj),
                                          "end_time": end.strftime("%Y-%m-%d %H:%M"), **fields})
        return {"start_time": datetime.fromisoformat(event["start_time"]).strftime("%Y-%m-%d %H:%M"),
                "location": event["location"]}

    def ledger_rows(self, obj):
        return [e for e in self.env.calendar.events.values() if e.description == self.key(obj)]

    def verify(self, obj, row):
        original = self.env.calendar.events[self.ids[obj]]
        return (row.location == original.location and row.start_time - original.start_time == timedelta(days=7)
                and row.end_time - row.start_time == timedelta(hours=1))

    def mutations(self):
        return len(self.env.calendar.events)
