"""What each message of a session cost and which models and connections answered it, read from its journal.

A message is one user message and everything it set off up to the next one: the model's calls, compaction, the
session-title and next-question requests. Rewound messages leave the list, but what they cost stays in the running
total, which is what was spent. Old journals lack a call's connection and basis; those read as None (N/A)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from freehand import export, session
from freehand.runtime import agent as _agent


def connection_names() -> dict[str, str]:
    try:
        profiles = session.load_settings().get("connections") or {}
    except Exception:  # noqa: BLE001  unreadable settings: show the id-less fallback rather than fail the view
        return {}
    return {cid: str(p.get("name")) for cid, p in profiles.items() if isinstance(p, dict) and p.get("name")}


def call_of(ev: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    model = str(ev.get("request_model") or ev.get("model") or "")
    cost = ev.get("cost_usd")
    est = ev.get("estimated_usd")
    if cost is None and est is None and model:          # recorded before estimates existed
        u = {"usage": {"input_tokens": ev.get("input_tokens") or 0, "output_tokens": ev.get("output_tokens") or 0,
                       "input_tokens_details": {"cached_tokens": ev.get("cached_tokens") or 0,
                                                "cache_write_tokens": ev.get("cache_write_tokens") or 0}}}
        est = _agent.usage_of(u, {"model": model}).get("estimated_usd")
    provider = ev.get("provider")
    cid = ev.get("connection")
    return {"ts": ev.get("ts"), "model": model, "purpose": ev.get("purpose") or "reply",
            "connection": names.get(cid) if cid else None,
            "api": _agent._providers.FORMAT_NAMES.get(provider) if provider else None,
            "auth": ev.get("auth"), "input_tokens": int(ev.get("input_tokens") or 0),
            "cached_tokens": int(ev.get("cached_tokens") or 0), "output_tokens": int(ev.get("output_tokens") or 0),
            "cost_usd": cost, "estimated_usd": None if cost is not None else est,
            "basis": ev.get("cost_basis") or ("priced" if cost is not None else None)}


def _message(index: int, ts: Any) -> dict[str, Any]:
    return {"index": index, "ts": ts, "end": ts, "calls": [], "models": [], "cost_usd": 0.0, "estimated_usd": 0.0,
            "unpriced": 0, "total_usd": 0.0, "total_estimated_usd": 0.0}


def events(d: Path) -> list[dict[str, Any]]:
    """The journal with the side calls (titles, suggestions) merged in where they happened."""
    out = list(export.journal(d))
    try:
        side = (d / "log" / "side_calls.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    extra = []
    for raw in side:
        try:
            extra.append(json.loads(raw))
        except ValueError:
            continue
    # a stable sort: journal lines keep their order, a side call goes after what was written before it
    return sorted(out + extra, key=lambda e: float(e.get("ts") or 0))


def messages(d: Path) -> list[dict[str, Any]]:
    names = connection_names()
    out: list[dict[str, Any]] = []
    spent = estimated = 0.0
    current: dict[str, Any] | None = None
    for ev in events(d):
        kind = ev.get("kind")
        if kind == "user" and not ev.get("context_only") and not ev.get("queued"):
            current = _message(len(out), ev.get("ts"))
            out.append(current)
        elif kind == "rewind":
            del out[int(ev.get("users") or 0):]
            current = None
        elif kind == "model_call":
            if current is None:                      # a call before any message, or after a rewind: its own entry
                current = _message(len(out), ev.get("ts"))
                out.append(current)
            c = call_of(ev, names)
            current["calls"].append(c)
            if c["model"] and c["model"] not in current["models"]:
                current["models"].append(c["model"])
            if c["cost_usd"] is not None:
                current["cost_usd"] += c["cost_usd"]
                spent += c["cost_usd"]
            else:
                current["unpriced"] += 1
                current["estimated_usd"] += c["estimated_usd"] or 0.0
                estimated += c["estimated_usd"] or 0.0
        if current is not None and ev.get("ts") and kind not in ("rewind",):
            current["end"] = ev.get("ts")
            current["total_usd"], current["total_estimated_usd"] = round(spent, 6), round(estimated, 6)
    for m in out:
        m["cost_usd"], m["estimated_usd"] = round(m["cost_usd"], 6), round(m["estimated_usd"], 6)
    return out


def summary(d: Path) -> dict[str, Any]:
    """The sidebar card: totals, each model's share, dates and active time. Cached by the journal's size and time."""
    key = []
    for name in ("journal.jsonl", "side_calls.jsonl"):
        try:
            st = os.stat(d / "log" / name)
            key += [st.st_size, st.st_mtime_ns]
        except OSError:
            key += [0, 0]
    cache = d / ".state" / "usage_summary.json"
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if key and saved.get("key") == key:
            return saved["summary"]
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    names = connection_names()
    by_model: dict[str, dict[str, Any]] = {}
    first = last = None
    calls = 0
    for ev in events(d):
        ts = ev.get("ts")
        if ts:
            first, last = first or ts, ts
        if ev.get("kind") != "model_call":
            continue
        c = call_of(ev, names)
        calls += 1
        m = by_model.setdefault(c["model"] or "unknown", {"calls": 0, "input_tokens": 0, "output_tokens": 0,
                                                          "cost_usd": 0.0, "estimated_usd": 0.0, "unpriced": 0,
                                                          "connections": []})
        m["calls"] += 1
        m["input_tokens"] += c["input_tokens"]
        m["output_tokens"] += c["output_tokens"]
        if c["cost_usd"] is None:
            m["unpriced"] += 1
            m["estimated_usd"] += c["estimated_usd"] or 0.0
        else:
            m["cost_usd"] += c["cost_usd"]
        where = c["connection"] or c["api"]
        if where and where not in m["connections"]:
            m["connections"].append(where)
    msgs = messages(d)
    active = sum(max(float(m["end"] or 0) - float(m["ts"] or 0), 0) for m in msgs)
    for m in by_model.values():
        m["cost_usd"], m["estimated_usd"] = round(m["cost_usd"], 6), round(m["estimated_usd"], 6)
    out = {"cost_usd": round(sum(m["cost_usd"] for m in by_model.values()), 6),
           "estimated_usd": round(sum(m["estimated_usd"] for m in by_model.values()), 6),
           "unpriced": sum(m["unpriced"] for m in by_model.values()), "calls": calls, "messages": len(msgs),
           "input_tokens": sum(m["input_tokens"] for m in by_model.values()),
           "output_tokens": sum(m["output_tokens"] for m in by_model.values()),
           "first": first, "last": last, "active_s": round(active, 1), "models": by_model}
    if key:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps({"key": key, "summary": out}), encoding="utf-8")
        except OSError:
            pass
    return out


def money(n: float) -> str:
    return "<$0.01" if 0 < n < 0.01 else f"${n:.2f}"


def cost_text(exact: float, est: float, unpriced: int, approx: bool = False) -> str:
    """$0.42; ≈$0.42 for a plan or with estimated parts; ≈$0.05 est. for estimates only; N/A when nothing is known."""
    if not unpriced:
        return ("≈" if approx else "") + money(exact)
    if not exact:
        return f"≈{money(est)} est." if est > 0 else "N/A"
    return f"≈{money(exact + est)}"


def where(call: dict[str, Any]) -> str:
    return call.get("connection") or call.get("api") or "N/A"


def short(model: str) -> str:
    return str(model or "unknown").rsplit("/", 1)[-1]


def line(m: dict[str, Any]) -> str:
    """The web footer's words: models · providers · this message's cost · the running total."""
    calls = m.get("calls") or []
    approx = any(c.get("auth") in ("chatgpt", "copilot") for c in calls)
    wheres = list(dict.fromkeys(where(c) for c in calls if c["purpose"] == "reply"))
    total = cost_text(m["total_usd"], m["total_estimated_usd"], 1 if m["total_estimated_usd"] > 0 else 0, approx)
    return " · ".join([" → ".join(map(short, m["models"])) or "N/A", ", ".join(wheres) or "N/A",
                       cost_text(m["cost_usd"], m["estimated_usd"], m["unpriced"], approx), f"total {total}"])


def call_rows(m: dict[str, Any]) -> list[list[str]]:
    rows = [["Model", "Provider", "For", "In", "Cached", "Out", "Cost"]]
    for c in m["calls"]:
        cost = (money(c["cost_usd"]) if c["cost_usd"] is not None
                else f"≈{money(c['estimated_usd'])} est." if c.get("estimated_usd") else "N/A")
        rows.append([short(c["model"]), where(c), c["purpose"], f"{c['input_tokens']:,}", f"{c['cached_tokens']:,}",
                     f"{c['output_tokens']:,}", cost])
    return rows


def export_lines(d: Path) -> tuple[dict[Any, str], list[str]]:
    """For an export: each message's line keyed by its user event's time, and one closing line per model."""
    lines = {m["ts"]: line(m) for m in messages(d) if m["calls"] and m["ts"] is not None}
    s = summary(d)
    models = [f"{short(name)} ({', '.join(m['connections']) or 'N/A'}): {m['calls']} call{'s' * (m['calls'] != 1)}, "
              f"{cost_text(m['cost_usd'], m['estimated_usd'], m['unpriced'])}" for name, m in s["models"].items()]
    return lines, models


def mode() -> str:
    try:
        value = session.load_settings().get("message_usage")
    except Exception:  # noqa: BLE001
        value = None
    return value if value in ("always", "hover", "off") else "hover"
