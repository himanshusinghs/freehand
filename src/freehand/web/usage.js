/* What each message cost and which models answered it (under the reply), and a conversation's totals (a card on its
   sidebar row). Read from /api/sessions/<id>/usage; nothing here reaches the model. */
(() => {
  const money = (n) => n > 0 && n < 0.01 ? "<$0.01" : `$${(n || 0).toFixed(2)}`;
  const tokens = (n) => n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : String(n || 0);
  const short = (m) => String(m || "unknown").replace(/^.*\//, "");
  const plan = (auth) => auth === "chatgpt" || auth === "copilot";     // billed by plan: the figure is API prices
  // "$0.42", "≈$0.42" (a plan, or with estimated parts), "≈$0.05 est." (estimates only), "N/A" (nothing known)
  function cost(exact, est, unpriced, approx) {
    if (!unpriced) return (approx ? "≈" : "") + money(exact);
    if (!exact) return est > 0 ? `≈${money(est)} est.` : "N/A";
    return `≈${money(exact + est)}`;
  }
  const where = (c) => c.connection || c.api || "N/A";
  const usageMode = () => view.overview?.message_usage || "hover";
  const cache = new Map();                            // session id -> {at, data}

  async function load(id, summaryOnly = false) {
    const res = await api(`/api/sessions/${encodeURIComponent(id)}/usage${summaryOnly ? "?summary=1" : ""}`);
    return res;
  }

  function breakdown(m) {
    const table = el("table", "usage-calls");
    const head = el("tr");
    for (const h of ["Model", "Provider", "For", "In", "Cached", "Out", "Cost"]) head.append(el("th", "", h));
    table.append(head);
    for (const c of m.calls) {
      const row = el("tr");
      const priced = c.cost_usd !== null && c.cost_usd !== undefined;
      for (const v of [short(c.model), where(c), c.purpose, tokens(c.input_tokens), tokens(c.cached_tokens),
        tokens(c.output_tokens), priced ? money(c.cost_usd) : c.estimated_usd > 0 ? `≈${money(c.estimated_usd)} est.`
          : "N/A"]) row.append(el("td", "", v));
      if (!priced && c.estimated_usd > 0) row.title = `No price known for ${c.model}: estimated from a similar model's `
        + "rates. Set pricing_per_token or run freehand models --sync for an exact figure.";
      table.append(row);
    }
    return table;
  }

  function line(m) {
    const calls = m.calls || [];
    const approx = calls.some((c) => plan(c.auth));
    const wheres = [...new Set(calls.filter((c) => c.purpose === "reply").map(where))];
    const parts = [m.models.map(short).join(" → ") || "N/A", wheres.join(", ") || "N/A",
      cost(m.cost_usd, m.estimated_usd, m.unpriced, approx),
      `total ${cost(m.total_usd, m.total_estimated_usd, m.total_estimated_usd > 0 ? 1 : 0, approx)}`];
    const box = el("div", "usage-line");
    const button = el("button", "usage-sum", parts.join(" · "));
    button.type = "button";
    button.setAttribute("aria-expanded", "false");
    button.title = "Show each model call of this message";
    button.addEventListener("click", () => {
      const open = button.getAttribute("aria-expanded") !== "true";
      button.setAttribute("aria-expanded", String(open));
      box.querySelector(".usage-calls")?.remove();
      if (open) box.append(breakdown(m));
    });
    box.append(button);
    return box;
  }

  // Put each finished reply's line under it: the reply's .foot is keyed by the message number that started its turn.
  async function decorate() {
    const id = view.session;
    if (!id || usageMode() === "off") { document.querySelectorAll(".usage-line").forEach((n) => n.remove()); return; }
    let data;
    try { data = await load(id); } catch { return; }
    if (id !== view.session) return;
    const byIndex = new Map(data.messages.map((m) => [m.index, m]));
    log.classList.toggle("usage-hover", usageMode() === "hover");
    for (const foot of log.querySelectorAll(".say.final > .foot")) {
      const m = byIndex.get(Number(foot.dataset.n));
      foot.parentNode.querySelector(":scope > .usage-line")?.remove();
      if (m && m.calls.length) foot.after(line(m));
    }
    cache.delete(id);                                 // the totals moved: the card reads afresh
  }

  // a reply's footer is drawn when its turn folds, a history at once: one read for all of them, once they are there
  let pending = 0;
  const schedule = () => { clearTimeout(pending); pending = setTimeout(decorate, 150); };

  // ---- the sidebar card ----------------------------------------------------------------------------------------- //
  let card = null, timer = 0;
  const duration = (s) => s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.round(s % 3600 / 60)} min`
    : s >= 60 ? `${Math.round(s / 60)} min` : `${Math.round(s)} s`;
  const stamp = (t) => new Date(t * 1000).toLocaleString(undefined,
    { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

  function drawCard(row, title, s) {
    hide();
    card = el("div", "usage-card");
    card.setAttribute("role", "tooltip");
    card.id = "usage-card";
    row.setAttribute("aria-describedby", card.id);
    const approx = s.unpriced > 0;
    card.append(el("div", "usage-card-title", title || "Untitled"),
      el("div", "usage-card-total", cost(s.cost_usd, s.estimated_usd, s.unpriced, false)));
    if (s.first) {
      const sameDay = new Date(s.first * 1000).toDateString() === new Date(s.last * 1000).toDateString();
      const end = sameDay ? new Date(s.last * 1000).toLocaleTimeString(undefined,
        { hour: "2-digit", minute: "2-digit" }) : stamp(s.last);
      card.append(el("div", "usage-card-meta", `${stamp(s.first)} → ${end} · ${duration(s.active_s)} active`));
    }
    card.append(el("div", "usage-card-meta", `${s.messages} message${s.messages === 1 ? "" : "s"} · ${s.calls} model `
      + `call${s.calls === 1 ? "" : "s"} · ${tokens(s.input_tokens)} in · ${tokens(s.output_tokens)} out`));
    const whole = (s.cost_usd || 0) + (s.estimated_usd || 0);
    const models = Object.entries(s.models).sort((a, b) => (b[1].cost_usd + b[1].estimated_usd)
      - (a[1].cost_usd + a[1].estimated_usd));
    const list = el("div", "usage-card-models");
    for (const [name, m] of models) {
      const part = m.cost_usd + m.estimated_usd;
      const r = el("div", "usage-card-model");
      const bar = el("span", "usage-card-bar");
      bar.style.setProperty("--share", `${whole > 0 ? Math.max(2, part / whole * 100) : 0}%`);
      r.append(el("span", "usage-card-name", short(name)), el("span", "usage-card-where", m.connections.join(", ")
        || "N/A"), el("span", "usage-card-cost", cost(m.cost_usd, m.estimated_usd, m.unpriced, false)), bar);
      r.title = `${m.calls} call${m.calls === 1 ? "" : "s"} · ${tokens(m.input_tokens)} in · `
        + `${tokens(m.output_tokens)} out`;
      list.append(r);
    }
    card.append(list);
    if (approx) card.append(el("div", "usage-card-note", "Includes estimates for models without a known price."));
    if (!s.calls) card.append(el("div", "usage-card-note", "No model calls recorded."));
    document.body.append(card);
    const box = row.getBoundingClientRect(), own = card.getBoundingClientRect();
    card.style.left = `${Math.min(box.right + 8, innerWidth - own.width - 8)}px`;
    card.style.top = `${Math.max(8, Math.min(box.top, innerHeight - own.height - 8))}px`;
  }

  function hide() {
    clearTimeout(timer);
    document.querySelector("[aria-describedby='usage-card']")?.removeAttribute("aria-describedby");
    card?.remove();
    card = null;
  }

  function attach(row, s) {
    const show = () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const hit = cache.get(s.id);
        let data = hit && hit.updated === s.updated ? hit.data : null;
        if (!data) {
          try { data = (await load(s.id, true)).summary; } catch { return; }
          cache.set(s.id, { updated: s.updated, data });
        }
        if (row.isConnected && (row.matches(":hover") || row === document.activeElement)) drawCard(row, s.title, data);
      }, 400);
    };
    row.addEventListener("mouseenter", show);
    row.addEventListener("focus", show);
    row.addEventListener("mouseleave", hide);
    row.addEventListener("blur", hide);
    row.addEventListener("click", hide);
  }
  addEventListener("keydown", (e) => { if (e.key === "Escape") hide(); });
  addEventListener("scroll", hide, true);

  window.freehandUsage = { decorate, schedule, attach };
})();
