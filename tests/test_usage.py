"""Per-message usage: what each call records, how calls group into messages, and calls beside the conversation."""
from __future__ import annotations

import json

from fakes import FakeResponses, call, developer_texts, load_runtime, make_session, meta, say, transcript

from freehand import usage
from freehand.runtime import agent as rt


def journal(h):
    return [json.loads(x) for x in (h / "log" / "journal.jsonl").read_text().splitlines()]


def test_model_calls_record_source_and_basis_without_addresses(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, connection_id="c1", provider="openai-responses")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    calls = [e for e in journal(h) if e["kind"] == "model_call"]
    assert len(calls) == 2
    for c in calls:
        assert c["provider"] == "openai-responses" and c["connection"] == "c1" and c["cost_basis"] == "priced"
        assert "auth" in c and srv.url not in json.dumps(c)
    assert abs(sum(c["cost_usd"] for c in calls) - meta(h)["cost_usd"]) < 1e-5


def test_unpriced_calls_get_an_estimate_that_never_reaches_the_model(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, pricing_per_token=None, model="acme-mini-7")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    calls = [e for e in journal(h) if e["kind"] == "model_call"]
    assert all(c["cost_usd"] is None and c["cost_basis"] == "estimated" and c["estimate_class"] == "small"
               and c["estimated_usd"] > 0 for c in calls)
    assert meta(h)["cost_usd"] == 0 and meta(h)["cost_known"] is False
    status = [t for t in developer_texts(transcript(h)) if "[harness] turn 1" in t][0]
    assert "$" not in status


def test_estimate_classes_use_whole_words():
    assert [rt.estimate_class(m) for m in ("gemini-4-x", "gw-claude-haiku-9", "foo-pro", "llama-70b", "qwen-max")] \
        == ["medium", "small", "large", "medium", "large"]


def write_journal(d, events):
    (d / "log").mkdir(parents=True)
    (d / "log" / "journal.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))


def mc(ts, model, cost, **kw):
    return {"ts": ts, "kind": "model_call", "request_model": model, "input_tokens": 1000, "output_tokens": 100,
            "cost_usd": cost, **kw}


def test_messages_group_calls_keep_running_totals_and_drop_rewound_ones(tmp_path):
    write_journal(tmp_path, [
        {"ts": 1, "kind": "user", "text": "a"},
        mc(2, "m1", 0.1, provider="anthropic", connection="c1"), mc(3, "m2", 0.2),
        mc(4, "m1", 0.05, purpose="compaction"), mc(5, "m1", 0.01, purpose="title"),
        {"ts": 6, "kind": "user", "text": "steer", "queued": True},
        {"ts": 7, "kind": "user", "text": "b"}, mc(8, "m1", 0.3),
        {"ts": 9, "kind": "rewind", "users": 1},
        {"ts": 10, "kind": "user", "text": "c"}, mc(11, "old-model", None),     # an old line: no basis or estimate
    ])
    msgs = usage.messages(tmp_path)
    assert [m["models"] for m in msgs] == [["m1", "m2"], ["old-model"]]
    assert abs(msgs[0]["cost_usd"] - 0.36) < 1e-9 and abs(msgs[0]["total_usd"] - 0.36) < 1e-9
    assert [c["purpose"] for c in msgs[0]["calls"]] == ["reply", "reply", "compaction", "title"]
    assert msgs[0]["calls"][0]["api"] == "Anthropic Messages" and msgs[0]["calls"][1]["api"] is None
    # the rewound message's 0.30 was spent all the same
    assert abs(msgs[1]["total_usd"] - 0.66) < 1e-9 and msgs[1]["unpriced"] == 1
    assert msgs[1]["calls"][0]["estimated_usd"] > 0 and msgs[1]["calls"][0]["basis"] is None
    s = usage.summary(tmp_path)
    assert s["calls"] == 6 and s["messages"] == 2 and s["first"] == 1 and s["last"] == 11
    assert abs(s["cost_usd"] - 0.66) < 1e-9 and s["models"]["old-model"]["unpriced"] == 1
    assert s["models"]["m1"]["connections"] == ["Anthropic Messages"]
    assert usage.summary(tmp_path) == s                      # served from the cache


def test_side_calls_reach_journal_and_side_total_but_not_meta(tmp_path):
    (tmp_path / ".state").mkdir()
    (tmp_path / ".state" / "meta.json").write_text(json.dumps({"turn": 3, "cost_usd": 1.0}))
    resp = {"model": "gpt-6-sol", "usage": {"input_tokens": 1000, "output_tokens": 50}}
    rt.record_side_call(tmp_path, resp, {"model": "gpt-6-sol", "connection_id": "c9"}, "suggestion", "api_key")
    rt.record_side_call(tmp_path, resp, {"model": "gpt-6-sol"}, "title")
    assert not (tmp_path / "log" / "journal.jsonl").exists()     # its growth would read as another process at work
    lines = [json.loads(x) for x in (tmp_path / "log" / "side_calls.jsonl").read_text().splitlines()]
    assert [x["purpose"] for x in lines] == ["suggestion", "title"] and lines[0]["turn"] == 3
    assert lines[0]["connection"] == "c9" and lines[0]["auth"] == "api_key" and lines[0]["cost_usd"] > 0
    side = json.loads((tmp_path / ".state" / "side_usage.json").read_text())
    assert side["calls"] == 2 and abs(side["cost_usd"] - 2 * lines[0]["cost_usd"]) < 1e-9
    assert json.loads((tmp_path / ".state" / "meta.json").read_text())["cost_usd"] == 1.0
    # merged into the message they were made in
    (tmp_path / "log" / "journal.jsonl").write_text(json.dumps({"ts": 0, "kind": "user", "text": "a"}) + "\n")
    msgs = usage.messages(tmp_path)
    assert [c["purpose"] for c in msgs[0]["calls"]] == ["suggestion", "title"]


def test_exports_carry_each_messages_usage_and_a_per_model_line_but_no_address(tmp_path):
    from freehand import export, session
    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("model", "gpt-6-sol")
        h = session.create(tmp_path, interactive=True)
        a = rt.Agent(h)
        a.start()
        assert a.submit("go")[0] in ("replied", "done")
    finally:
        srv.close()
    host = srv.url.split("//")[1]
    page, notes = export.export_html(h), session.export_markdown(h)
    for text in (page, notes):
        assert "gpt-6-sol · OpenAI Responses · &lt;$0.01" in text or "gpt-6-sol · OpenAI Responses · <$0.01" in text
        assert "By model: gpt-6-sol (OpenAI Responses): 2 calls" in text and host not in text
