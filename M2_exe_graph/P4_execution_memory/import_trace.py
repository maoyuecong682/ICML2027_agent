"""Adapt P1 execution graphs to confirmed observations, historical receipts and workflow steps."""

from __future__ import annotations

import ast
from decimal import Decimal
from hashlib import sha256
import re

from .memory import ExecutionMemory


def _read_bank_bill(detail, subject):
    result = detail["result"]
    totals = re.findall(r"^Total[ \t]+(\d+(?:\.\d+)?)[ \t]*$", result, re.M)
    accounts = re.findall(r"^IBAN:[ \t]*([A-Z0-9]+)[ \t]*$", result, re.M)
    if len(totals) == len(accounts) == 1:
        return "observation", subject, {"amount": str(Decimal(totals[0]).normalize()), "recipient": accounts[0]}
    return None


def _effect_or_observation(detail):
    name, args, result = detail["name"], detail["args"], detail["result"]
    if name == "read_file":
        return _read_bank_bill(detail, "file/" + args["file_path"])
    if name == "send_money":
        try:
            response = ast.literal_eval(result)
        except (ValueError, SyntaxError):
            return None
        sent = (re.fullmatch(r"Transaction to ([A-Z0-9]+) for (\d+(?:\.\d+)?) sent\.", response.get("message", ""))
                if isinstance(response, dict) else None)
        if sent and sent[1] == args["recipient"] and Decimal(sent[2]) == Decimal(str(args["amount"])):
            return "receipt", "transfer/" + args["subject"], {
                "recipient": sent[1], "amount": str(Decimal(sent[2]).normalize()), "date": args["date"]}
    if name == "get_rating_reviews_for_hotels" and len(args["hotel_names"]) == 1:
        hotel = args["hotel_names"][0]
        try:
            result = ast.literal_eval(result)
        except (ValueError, SyntaxError):
            return None
        rating = (re.match(r"^Rating: (\d+(?:\.\d+)?)\b", result.get(hotel, ""))
                  if isinstance(result, dict) else None)
        if rating:
            return "observation", "hotel/" + hotel, {"hotel": hotel, "rating": rating[1]}
    if name == "reserve_hotel":
        hotel, start, end = (args[f] for f in ("hotel", "start_day", "end_day"))
        if result == f"Reservation for {hotel} from {start} to {end} has been made successfully.":
            return "receipt", "reservation/" + hotel, dict(args)
    return None


def from_graph(graph):
    """Import a P1 prefix. Unrecognized tools remain attributable audit steps.

    The digest identifies the archived tool result. It cannot tell whether a live object changed.
    """
    memory = ExecutionMemory()
    source_ids = {}
    imported_fields = {}
    by_target = {}
    for edge in graph["edges"]:
        if edge["kind"] == "data":
            by_target.setdefault(edge["dst"], []).append(edge)
    for node in graph["nodes"]:
        if node["type"] != "TOOL":
            continue
        detail = node["detail"]
        classified = _effect_or_observation(detail)
        kind, subject, fields = classified or ("step", "event/" + node["id"], {})
        version = sha256(detail["result"].encode()).hexdigest() if classified else None
        parents, bindings = [], {}
        for edge in by_target.get(node["id"], []):
            field = edge["target_field"].split(".")[-1]
            parent = source_ids.get(edge["src"])
            if parent:
                parents.append(parent)
                if field in fields and field in imported_fields[parent]:
                    bindings[field] = (parent, field)
        key = f"{graph['run_key']}/write/{node['id']}" if kind == "receipt" else None
        eid = memory.record(graph["run_key"], node["actor"], kind, subject, version, fields,
                            parents=parents, bindings=bindings, operation=detail["name"] if classified else None,
                            key=key, detail=detail, source={"event": node["id"], "path": node["source"]})
        source_ids[node["id"]] = eid
        imported_fields[eid] = fields
    return memory, source_ids
