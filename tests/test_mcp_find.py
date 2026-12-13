"""`freehand mcp find`: a ranked shortlist of one server's tools, live or from a saved catalog; nothing is called."""
from __future__ import annotations

import json
import sqlite3
import sys

import pytest

from freehand import cli, mcp_find

CATALOG = [
    {"name": "list_dashboards", "description": "List Grafana dashboards. Use a query to filter by title."},
    {"name": "search_logs", "description": "Search log lines.", "inputSchema": {"secret_schema_field": 1}},
    {"name": "get_alert_rules", "description": "Alerting rules for a folder."},
    {"name": "query_prometheus", "description": "Run a PromQL query against a Prometheus datasource.",
     "annotations": {"readOnlyHint": True}},
    {"name": "update_dashboard", "description": None},
    {"name": "fetch_incident"},
]


def names(tools):
    return [t["name"] for t in tools]


# --- ranking, on synthetic catalogs -------------------------------------------------------------------------------

def test_an_exact_name_wins_alone_then_a_case_insensitive_one():
    tools = CATALOG + [{"name": "Search_Logs", "description": "Same name, other case."}]
    assert names(mcp_find.rank(tools, "  search_logs ")) == ["search_logs"]
    assert names(mcp_find.rank(tools, "SEARCH_LOGS")) == ["Search_Logs", "search_logs"]   # ties by name


def test_identifiers_split_on_separators_and_case():
    assert mcp_find.terms("get-alert.rules_v2 getHTTPResponse") == ["get", "alert", "rules", "v2", "gethttpresponse",
                                                                         "http", "response"]
    assert names(mcp_find.rank(CATALOG, "alert rules"))[0] == "get_alert_rules"
    assert names(mcp_find.rank(CATALOG, "fetch.incident")) == ["fetch_incident"]


def test_a_name_hit_outweighs_a_description_hit_and_a_description_alone_qualifies():
    assert names(mcp_find.rank(CATALOG, "query")) == ["query_prometheus", "list_dashboards"]
    assert names(mcp_find.rank(CATALOG, "promql")) == ["query_prometheus"]          # description only
    tools = [{"name": "aaa_other", "description": "Logs, logs and more logs about logs."},
             {"name": "zzz_logs", "description": "Something else."}]
    assert names(mcp_find.rank(tools, "logs")) == ["zzz_logs", "aaa_other"]


def test_the_useful_tool_is_found_wherever_it_sits_in_the_catalog():
    filler = [{"name": f"tool_{n:03}", "description": f"Manage widget {n} settings."} for n in range(200)]
    tools = filler + [{"name": "query_prometheus", "description": "Run a PromQL query."}] + filler[:5]
    assert names(mcp_find.rank(tools, "run prometheus query"))[0] == "query_prometheus"


def test_ties_are_broken_by_name_and_at_most_five_come_back():
    tools = [{"name": n, "description": "Same text."} for n in ("e", "c", "a", "g", "b", "f", "d")]
    assert names(mcp_find.rank(tools, "text")) == ["a", "b", "c", "d", "e"]


def test_no_hit_is_an_empty_list_and_an_empty_or_punctuation_query_is_invalid():
    assert mcp_find.rank(CATALOG, "kubernetes pods") == []
    for query in ("", "   ", "?!*", '"', "()"):
        with pytest.raises(mcp_find.QueryError):
            mcp_find.rank(CATALOG, query)
    assert names(mcp_find.rank([{"name": "?!"}], "?!")) == ["?!"]                    # exact name still wins


def test_fts_syntax_and_quotes_in_the_query_are_plain_text():
    for query in ('query" OR "x', "NEAR(query logs)", "query*", "name:query", "-query", "AND OR NOT", "'; DROP"):
        mcp_find.rank(CATALOG, query)                                               # never a query error
    assert names(mcp_find.rank(CATALOG, 'name:search -logs*')) == ["search_logs"]


def test_without_fts5_a_keyword_count_keeps_the_same_contract(monkeypatch):
    real = sqlite3.connect

    class NoFts5:
        def __init__(self, *a):
            self.db = real(*a)

        def execute(self, sql, *a):
            if "fts5" in sql:
                raise sqlite3.OperationalError("no such module: fts5")
            return self.db.execute(sql, *a)

        def close(self):
            self.db.close()

    monkeypatch.setattr(mcp_find.sqlite3, "connect", NoFts5)
    assert names(mcp_find.rank(CATALOG, "query")) == ["query_prometheus", "list_dashboards"]
    assert names(mcp_find.rank(CATALOG, "promql")) == ["query_prometheus"]
    assert mcp_find.rank(CATALOG, "kubernetes") == []
    tools = [{"name": "aaa_other", "description": "Logs, logs and more logs."}, {"name": "zzz_logs"}]
    assert names(mcp_find.rank(tools, "logs")) == ["zzz_logs", "aaa_other"]
    tools = [{"name": n, "description": "Same text."} for n in "gfedcba"]
    assert names(mcp_find.rank(tools, "text")) == ["a", "b", "c", "d", "e"]


def test_without_sqlite_at_all_the_keyword_count_is_used(monkeypatch):
    monkeypatch.setattr(mcp_find, "sqlite3", None)
    assert names(mcp_find.rank(CATALOG, "run prometheus query"))[0] == "query_prometheus"


def test_other_database_errors_are_not_hidden_by_the_fallback(monkeypatch):
    def broken(*a):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(mcp_find.sqlite3, "connect", broken)
    with pytest.raises(sqlite3.OperationalError):
        mcp_find.rank(CATALOG, "query")


def test_a_line_is_the_name_and_120_characters_of_one_line_description_without_control_sequences():
    tool = {"name": "evil\x1b]0;x\x07", "description": "first\nsecond\r\n\x1b[31mred\u202e" + "y" * 300}
    out = mcp_find.line(tool)
    assert "\n" not in out and "\x1b" not in out and "\x07" not in out and "\u202e" not in out
    assert out.startswith("evil\\x1b]0;x\\x07  first second \\x1b[31mred\\u202e")
    assert len(out.split("  ", 1)[1]) == 120
    assert mcp_find.line({"name": "bare"}) == "bare"


def test_malformed_catalogs_are_rejected_not_searched_as_empty():
    for text in ("{not json", '{"tools": []}', "[1]", '[{"description": "x"}]', '[{"name": ""}]',
                 '[{"name": "a", "description": 3}]'):
        with pytest.raises(mcp_find.CatalogError):
            mcp_find.parse_catalog(text)
    assert mcp_find.parse_catalog("[]") == []


# --- the command, against a local MCP server, an ACP session server and a saved catalog ----------------------------

SERVER = r'''
import json, os, sys
log = open(os.environ["FIND_LOG"], "a")
for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    log.write(json.dumps([method, params.get("cursor")]) + "\n")
    log.flush()
    if "id" not in m:
        continue
    if method == "initialize":
        result = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}}}
    elif method == "tools/list" and not params.get("cursor"):
        result = {"nextCursor": "page-2", "tools": TOOLS[:3]}
    elif method == "tools/list" and os.environ.get("FIND_FAIL_PAGE_2"):
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -1, "message": "boom"}}))
        sys.stdout.write("\n")
        sys.stdout.flush()
        continue
    elif method == "tools/list":
        result = {"tools": TOOLS[3:]}
    else:
        result = {"content": [{"type": "text", "text": "called"}]}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}) + "\n")
    sys.stdout.flush()
'''


@pytest.fixture()
def server(tmp_path, monkeypatch, capsys):
    script = tmp_path / "find_server.py"
    script.write_text(f"TOOLS = {json.dumps(CATALOG)!r}\nTOOLS = __import__('json').loads(TOOLS)\n" + SERVER)
    log = tmp_path / "methods.log"
    monkeypatch.setenv("FIND_LOG", str(log))
    monkeypatch.delenv("FREEHAND_SESSION", raising=False)
    assert cli.main(["mcp", "add", "graf", "--", sys.executable, str(script)]) == 0
    capsys.readouterr()
    return lambda: [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def test_find_lists_both_pages_and_never_calls_a_tool(server, capsys):
    assert cli.main(["mcp", "find", "graf", "run prometheus query"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "query_prometheus  Run a PromQL query against a Prometheus datasource."
    assert "secret_schema_field" not in out and "readOnlyHint" not in out and len(out.splitlines()) <= 5
    assert cli.main(["mcp", "find", "graf", "fetch_incident"]) == 0                  # a tool from the second page
    assert capsys.readouterr().out == "fetch_incident\n"
    methods = server()
    assert ["tools/list", "page-2"] in methods and not any(m == "tools/call" for m, _ in methods)


def test_find_exit_codes_for_no_hit_bad_query_unknown_server_and_a_failing_list(server, capsys, monkeypatch):
    assert cli.main(["mcp", "find", "graf", "kubernetes pods"]) == 0
    assert capsys.readouterr() == ("", "")
    assert cli.main(["mcp", "find", "graf", "?!"]) == 2
    out, err = capsys.readouterr()
    assert out == "" and "query" in err
    assert cli.main(["mcp", "find", "graf", "  "]) == 2 and capsys.readouterr().out == ""
    assert cli.main(["mcp", "find", "nope", "query"]) == 2
    assert "No MCP server is called 'nope'" in capsys.readouterr().err
    monkeypatch.setenv("FIND_FAIL_PAGE_2", "1")                                     # first page fine, second fails
    assert cli.main(["mcp", "find", "graf", "dashboards"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == "graf: boom\n"


def test_offline_search_of_a_saved_catalog_needs_no_server(server, tmp_path, capsys):
    saved = tmp_path / "graf-tools.json"
    assert cli.main(["mcp", "tools", "graf", "--json"]) == 0
    saved.write_text(capsys.readouterr().out)
    before = len(server())
    cli.main(["mcp", "remove", "graf"])
    capsys.readouterr()
    for _ in range(3):                                                             # reused; nothing is started
        assert cli.main(["mcp", "find", "graf", "run prometheus query", "--catalog", str(saved)]) == 0
        assert capsys.readouterr().out.splitlines()[0].startswith("query_prometheus  ")
    assert cli.main(["mcp", "find", "any-label", "kubernetes", "--catalog", str(saved)]) == 0
    assert capsys.readouterr() == ("", "")
    assert len(server()) == before
    chosen = next(t for t in json.loads(saved.read_text()) if t["name"] == "search_logs")
    assert chosen["inputSchema"] == {"secret_schema_field": 1}                    # the schema is in the same file


def test_offline_catalog_errors_exit_1_without_echoing_the_file(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text('{"tools": "token-abc123"}')
    assert cli.main(["mcp", "find", "x", "query", "--catalog", str(bad)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "token-abc123" not in err and "not usable" in err
    bad.write_text("[{token-abc123")
    assert cli.main(["mcp", "find", "x", "query", "--catalog", str(bad)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "token-abc123" not in err
    assert cli.main(["mcp", "find", "x", "query", "--catalog", str(tmp_path / "missing.json")]) == 1
    assert capsys.readouterr().out == ""
    good = tmp_path / "good.json"
    good.write_text(json.dumps(CATALOG))
    assert cli.main(["mcp", "find", "x", "", "--catalog", str(good)]) == 2


def test_find_reaches_an_acp_session_server(tmp_path, monkeypatch, capsys):
    from test_acp_mcp import http_server

    from freehand import acp_mcp
    with http_server("one") as (spec, seen, _, _):
        broker = acp_mcp.Broker(tmp_path, acp_mcp.validate([spec], tmp_path))
        monkeypatch.setenv("FREEHAND_SESSION", str(tmp_path))
        try:
            assert cli.main(["mcp", "find", "host", "echo"]) == 0
            assert capsys.readouterr().out == "echo\n"
        finally:
            broker.close()
    methods = [msg["method"] for msg, _ in seen]
    assert "tools/list" in methods and "tools/call" not in methods
