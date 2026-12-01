"""Versioned execution evidence, conservative object lookup, and durable checkpoints."""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import zlib


MAGIC = b"M2E1"


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _deliver(fields, max_bytes):
    if max_bytes is not None and len(encode(fields)) > max_bytes:
        return None
    return deepcopy(fields)


class ExecutionMemory:
    """One coordinated execution-layer store. Only record evidence verified by the caller."""

    def __init__(self):
        self._events = {}
        self._by_version = defaultdict(list)
        self._receipts = defaultdict(list)
        self._next = 1

    def __len__(self):
        return len(self._events)

    def record(self, task, actor, kind, subject, version, fields, *, parents=(),
               operation=None, key=None, detail=None, bindings=None, source=None):
        """Record one completed tool event. Bindings map a result field to a source field.

        For a transformed field, use parents to express dependence without declaring equality.
        For a successful write, key must identify the individual logical write.
        """
        if kind not in ("observation", "receipt", "step"):
            raise ValueError(f"Unknown evidence kind: {kind}")
        if not all(isinstance(v, str) and v for v in (task, actor, subject)):
            raise ValueError("task, actor and subject need non-empty identifiers")
        if version is not None and not isinstance(version, str):
            raise ValueError("Use an opaque string for the observed version")
        if kind == "receipt" and not (isinstance(key, str) and key):
            raise ValueError("Receipts require a logical write key")
        if key is not None and kind != "receipt":
            raise ValueError("Only receipts have a logical write key")
        if operation is not None and not (isinstance(operation, str) and operation):
            raise ValueError("Expected a non-empty operation name")
        if not isinstance(fields, dict) or not all(isinstance(f, str) and f for f in fields):
            raise ValueError("Expected named JSON fields")
        # Normalize and detach caller-owned containers before adding edges or indexes.
        fields = json.loads(encode(fields))
        sources = {}
        if not isinstance(parents, (list, tuple)) or not all(isinstance(p, str) for p in parents):
            raise ValueError("Parents must be an ordered sequence of event IDs")
        parent_ids = list(parents)
        if bindings is not None and not isinstance(bindings, dict):
            raise ValueError("Expected a binding map")
        for field, pair in (bindings or {}).items():
            if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(isinstance(p, str) for p in pair):
                raise ValueError("A binding requires an event ID and a source field")
            origin, origin_field = pair
            if origin not in self._events:
                raise ValueError(f"Unknown binding source: {origin}")
            observed = self._events[origin]["fields"]
            if field not in fields or origin_field not in observed:
                raise ValueError("A field binding points to an absent field")
            if encode(observed[origin_field]) != encode(fields[field]):
                raise ValueError("Bound fields must agree")
            sources[field] = [origin, origin_field]
            parent_ids.append(origin)
        parent_ids = list(dict.fromkeys(parent_ids))
        if any(parent not in self._events for parent in parent_ids):
            raise ValueError("Dependencies must have been recorded first")
        event = {"id": f"e{self._next}", "task": task, "actor": actor, "kind": kind,
                 "subject": subject, "version": version, "fields": fields}
        for name, value in (("parents", parent_ids), ("bindings", sources), ("operation", operation),
                            ("key", key), ("source", source), ("detail", detail)):
            if value is not None and value != [] and value != {}:
                event[name] = value
        event = json.loads(encode(event))
        self._add(event)
        self._next += 1
        return event["id"]

    def _add(self, event):
        self._events[event["id"]] = event
        self._by_version[event["subject"], event["version"], event["kind"]].append(event["id"])
        if event["kind"] == "receipt":
            self._receipts[event["key"]].append(event["id"])

    def events(self):
        return deepcopy(list(self._events.values()))

    def _sources_current(self, event, current_versions):
        pending = list(event.get("parents", []))
        checked = set()
        while pending:
            parent_id = pending.pop()
            if parent_id in checked:
                continue
            checked.add(parent_id)
            parent = self._events[parent_id]
            if parent["kind"] == "receipt":
                # Verified historical effect, independent of later edits to its inputs.
                if self.write_status(parent["key"]) != "recorded":
                    return False
                continue
            if not parent["version"] or current_versions.get(parent["subject"]) != parent["version"]:
                return False
            if self._conflicts(parent):
                return False
            pending.extend(parent.get("parents", []))
        return True

    def _conflicts(self, event):
        """Same object and revision with incompatible evidence must survive a task cut."""
        if event["kind"] == "receipt":
            return [eid for eid in self._receipts[event["key"]] if eid != event["id"]]
        others = self._by_version[event["subject"], event["version"], event["kind"]]
        disagree = []
        for eid in others:
            if eid == event["id"]:
                continue
            fields = self._events[eid]["fields"]
            if any(encode(fields[k]) != encode(event["fields"][k]) for k in fields.keys() & event["fields"].keys()):
                disagree.append(eid)
        return disagree

    def lookup(self, subject, version, fields, *, kind="observation", max_bytes=None,
               current_versions=None, actor=None):
        """Project all required fields or return None. Mixed versions are never joined.

        For derived observations, pass current_versions for their source objects too.
        Caller provides the version observed in the live environment. Missing versions miss.
        """
        fields = tuple(dict.fromkeys(fields))
        if not version or not fields:
            return None
        observed = {}
        versions = dict(current_versions or {})
        versions[subject] = version
        for event_id in self._by_version.get((subject, version, kind), ()):
            event = self._events[event_id]
            if actor is not None and event["actor"] != actor:
                continue
            if kind == "receipt" and self.write_status(event["key"]) != "recorded":
                return None
            if kind != "receipt" and not self._sources_current(event, versions):
                continue
            for field in fields:
                if field not in event["fields"]:
                    continue
                value = event["fields"][field]
                if field in observed and encode(observed[field]) != encode(value):
                    return None
                observed[field] = value
        return _deliver(observed, max_bytes) if len(observed) == len(fields) else None

    def write_status(self, key):
        """Return absent, recorded, or ambiguous; only the live tool can prove a missing effect."""
        ids = self._receipts.get(key, ())
        if not ids:
            return "absent"
        # Each recorded receipt represents an observed external effect. Multiple receipts
        # without a common stable effect identifier might be two successful payments.
        if len(ids) > 1:
            return "ambiguous"
        return "recorded"

    def receipt(self, key, *, max_bytes=None):
        if self.write_status(key) != "recorded":
            return None
        return _deliver(self._events[self._receipts[key][0]]["fields"], max_bytes)

    def workflow(self, task):
        """A prior task's operation sequence, without old arguments, IDs or permission to act."""
        return [e["operation"] for e in self._events.values()
                if e["task"] == task and "operation" in e]

    def workflow_template(self, task, targets=None):
        """Expose operation/field dependencies using local step numbers and zero old values."""
        events = self.simplify(targets)._events if targets is not None else self._events
        events = [e for e in events.values() if e["task"] == task and "operation" in e]
        step = {e["id"]: i for i, e in enumerate(events)}
        return [{"operation": e["operation"], "kind": e["kind"],
                 "fields": sorted(e["fields"]),
                 "parents": [step[p] for p in e.get("parents", []) if p in step],
                 "bindings": {field: [step[p], name]
                              for field, (p, name) in e.get("bindings", {}).items() if p in step}}
                for e in events]

    def task_slice(self, task):
        """Keep this task plus its explicit upstream evidence, including earlier tasks."""
        return self.simplify(e["id"] for e in self._events.values() if e["task"] == task)

    def simplify(self, targets=None):
        """Drop raw tool text and keep the selected events' transitive evidence."""
        if targets is None:
            retain = set(self._events)
        else:
            retain = set()
            pending = list(targets)
            while pending:
                event_id = pending.pop()
                if event_id not in retain:
                    retain.add(event_id)
                    event = self._events[event_id]
                    pending.extend(event.get("parents", []))
                    pending.extend(self._conflicts(event))
        reduced = ExecutionMemory()
        for event_id, event in self._events.items():
            if event_id in retain:
                reduced._add({k: deepcopy(v) for k, v in event.items() if k != "detail"})
        reduced._next = self._next
        return reduced

    def _packet(self, targets=None):
        # Retain event identity, role, version, source and all edges. Identical assertions
        # share one field map in the packet while separate calls keep separate receipts.
        events = self.simplify(targets)._events.values()
        field_ids, dictionaries, rows = {}, [], []
        for event in events:
            field_map = event["fields"]
            signature = encode(field_map)
            if signature not in field_ids:
                field_ids[signature] = len(dictionaries)
                dictionaries.append(field_map)
            row = dict(event)
            row["fields"] = field_ids[signature]
            rows.append(row)
        return {"next": self._next, "fields": dictionaries, "events": rows}

    def pack(self, targets=None):
        """Portable binary snapshot; leave targets unset to preserve all supported queries."""
        return MAGIC + zlib.compress(encode(self._packet(targets)), level=6)

    def save(self, path, targets=None):
        """Replace a durable checkpoint after the entire new packet has been written."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            temporary_path = Path(tmp.name)
        try:
            with temporary_path.open("wb") as handle:
                handle.write(self.pack(targets))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)

    @classmethod
    def load(cls, path):
        return cls.unpack(Path(path).read_bytes())

    @classmethod
    def unpack(cls, blob):
        if not blob.startswith(MAGIC):
            raise ValueError("Unrecognized execution-memory format")
        try:
            decoder = zlib.decompressobj()
            payload = decoder.decompress(blob[len(MAGIC):])
            if not decoder.eof or decoder.unused_data:
                raise ValueError("Incomplete checkpoint or unexpected trailing bytes")
            packet = json.loads(payload)
        except (zlib.error, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("Unreadable execution-memory snapshot") from exc
        if not isinstance(packet, dict) or set(packet) != {"next", "fields", "events"}:
            raise ValueError("Invalid checkpoint header")
        if type(packet["next"]) is not int or packet["next"] < 1:
            raise ValueError("Invalid checkpoint counter")
        if not isinstance(packet["fields"], list) or not isinstance(packet["events"], list):
            raise ValueError("Expected checkpoint field and event arrays")
        memory = cls()
        for row in packet["events"]:
            required = {"id", "subject", "actor", "task", "kind", "fields", "version"}
            optional = {"parents", "bindings", "key", "source", "operation"}
            if not isinstance(row, dict) or not required <= row.keys() <= required | optional:
                raise ValueError("Invalid checkpoint event schema")
            event = dict(row)
            eid = event.pop("id")
            index = event["fields"]
            if type(index) is not int or not 0 <= index < len(packet["fields"]):
                raise ValueError("Invalid checkpoint field dictionary index")
            event["fields"] = packet["fields"][index]
            if not isinstance(eid, str) or eid[:1] != "e" or not eid[1:].isascii() or not eid[1:].isdigit():
                raise ValueError("Invalid checkpoint event ID")
            number = int(eid[1:])
            if not memory._next <= number < packet["next"] or eid != f"e{number}":
                raise ValueError("Invalid checkpoint event order or counter")
            # A dependency slice may have gaps in the original numbering. Restore
            # the retained IDs while validating the same invariants as live writes.
            memory._next = number
            memory.record(**event)
        memory._next = packet["next"]
        return memory
