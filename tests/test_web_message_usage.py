"""Real browser: each reply's model, provider and cost under it (Always / On hover / Off), and the sidebar card."""
from __future__ import annotations

import json
import threading

import browser_ui as ui
from fakes import FakeResponses, call, say
import test_web_e2e as e2e

from freehand import server, session

chrome_page = e2e.chrome_page


def send(page, text):
    page.eval(f"""(() => {{
        const inp = document.getElementById('input');
        inp.value = {json.dumps(text)};
        inp.dispatchEvent(new Event('input'));
        document.getElementById('composer').requestSubmit();
    }})()""")


def hover(page, selector):
    x, y = page.eval(f"""(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();
        return [r.x + r.width / 2, r.y + r.height / 2]; }})()""")
    page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})


def test_web_usage_line_modes_breakdown_and_sidebar_card(tmp_path, isolated_home, chrome_page):
    srv = FakeResponses([[call("bash", 1, command="true")], [say("first done")], [say("second done")]])
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("model", "gpt-6-sol")                 # a built-in price: an exact figure
        session.set_trust(tmp_path, True)
        session.save_setting("message_usage", "always")
        address = server.address(httpd, hub)
        chrome_page.navigate(address)
        chrome_page.wait_for("Boolean(view.overview && view.overview.version)")
        send(chrome_page, "one")
        chrome_page.wait_for("document.querySelectorAll('.say > .usage-line').length === 1")
        send(chrome_page, "two")
        chrome_page.wait_for("document.querySelectorAll('.say > .usage-line').length === 2")
        lines = chrome_page.eval("[...document.querySelectorAll('.usage-sum')].map(b => b.textContent)")
        assert all(x.startswith("gpt-6-sol · OpenAI Responses · ") and " · total <$0.01" in x for x in lines), lines
        assert "N/A" not in lines[1] and srv.url.split("//")[1] not in "".join(lines)   # no address shown
        # the first message took two calls; its breakdown lists both
        ui.click(chrome_page, ".say > .usage-line .usage-sum")
        ui.review_screenshots(chrome_page, "usage-breakdown")
        rows = chrome_page.wait_for("document.querySelectorAll('.usage-calls tr').length")
        assert rows == 3, rows                                     # header and two calls
        # on hover: the line is there but invisible until the reply is pointed at
        chrome_page.eval("document.querySelector('#settings-dialog, dialog')?.close?.()")
        session.save_setting("message_usage", "hover")
        chrome_page.eval("view.overview.message_usage = 'hover'; window.freehandUsage.decorate()")
        chrome_page.wait_for("document.getElementById('log').classList.contains('usage-hover')")
        opacity = "getComputedStyle(document.querySelectorAll('.say > .usage-line')[1]).opacity"
        chrome_page.wait_for(f"{opacity} === '0'")
        hover(chrome_page, ".say.final:last-of-type")
        chrome_page.wait_for(f"{opacity} === '1'")
        # off: no line at all
        chrome_page.eval("view.overview.message_usage = 'off'; window.freehandUsage.decorate()")
        chrome_page.wait_for("!document.querySelector('.usage-line')")
        # the sidebar card, from the pointer and from the keyboard
        hover(chrome_page, "#sessions .row")
        text = chrome_page.wait_for("document.querySelector('.usage-card')?.textContent")
        assert "gpt-6-sol" in text and "2 messages · 3 model calls" in text and "active" in text, text
        ui.review_screenshots(chrome_page, "usage-card")
        assert chrome_page.eval("document.querySelector('#sessions .row').getAttribute('aria-describedby')") \
            == "usage-card"
        chrome_page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 900, "y": 5})
        chrome_page.wait_for("!document.querySelector('.usage-card')")
        chrome_page.eval("document.querySelector('#sessions .row').focus()")
        chrome_page.wait_for("Boolean(document.querySelector('.usage-card'))")
        ui.key(chrome_page, "Escape")
        chrome_page.wait_for("!document.querySelector('.usage-card')")
        assert not chrome_page.exceptions, f"JS exceptions: {chrome_page.exceptions}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.close()
