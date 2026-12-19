# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""Deterministic, fail-closed evaluator for schemas/IMPACT_GATE_RULES.json (Pre-Flight Impact Gate)."""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Dict, List

MISSING = object()
_TOK = re.compile(r"([^.\[\]]+)|\[(\*|\d+)\]")


def _walk(node: Any, path: str) -> List[Any]:
    cur = [node]
    for key, idx in _TOK.findall(path):
        nxt: List[Any] = []
        for n in cur:
            if key:
                nxt.append(n[key] if isinstance(n, dict) and key in n else MISSING)
            elif idx == "*":
                nxt.extend(n if isinstance(n, list) else [MISSING])
            else:
                i = int(idx)
                nxt.append(n[i] if isinstance(n, list) and i < len(n) else MISSING)
        cur = nxt
    return cur


def set_path(rec: Dict[str, Any], path: str, value: Any) -> None:
    toks = [(k, i) for k, i in _TOK.findall(path)]
    node = rec
    for n, (k, i) in enumerate(toks):
        last = n == len(toks) - 1
        if k:
            if last:
                node[k] = value
            else:
                node = node[k]
        else:
            if last:
                node[int(i)] = value
            else:
                node = node[int(i)]


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _op(op: str, vals: List[Any], exp: Any) -> bool:
    if op == "all_in":
        return bool(vals) and all(v is not MISSING and v in exp for v in vals)
    v = vals[0] if len(vals) == 1 else MISSING
    if v is MISSING:
        return False
    if op == "eq":
        return (v is exp) if isinstance(exp, bool) else (v == exp and not isinstance(v, bool))
    if op == "neq":
        return not _op("eq", vals, exp)
    if op == "gte":
        return _num(v) and v >= exp
    if op == "lte":
        return _num(v) and v <= exp
    if op == "in":
        return v in exp
    if op == "non_empty":
        if v is None:
            return False
        if isinstance(v, (str, list, dict)):
            return len(v) > 0
        return True
    if op == "min_length":
        return isinstance(v, list) and len(v) >= exp
    raise ValueError(f"unknown operator {op}")


def evaluate(record: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    results, failed = {}, []
    for chk in rules["checks"]:
        det = [{"field": c["field"], "op": c["op"], "ok": _op(c["op"], _walk(record, c["field"]), c["value"])}
               for c in chk["conditions"]]
        ok = all(d["ok"] for d in det)
        results[chk["id"]] = {"name": chk["name"], "pass": ok, "conditions": det}
        if not ok:
            failed.append(chk["id"])
    return {"verdict": "PASS" if not failed else "BLOCKED", "failed_checks": failed, "check_results": results}


def load_rules(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)
