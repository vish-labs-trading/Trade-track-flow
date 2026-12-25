// News view: earnings ahead, moves from yesterday's close, and headlines/filings for your tickers.
// Mounted in the app's News tab and on the full /news page. Reads /api/news; everything shown is escaped.
"use strict";
(function () {
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const safe = (u) => /^https?:\/\//i.test(String(u || "")) ? u : null;
  const ny = (iso, opts) => new Date(iso).toLocaleString("en-US", {timeZone: "America/New_York", ...opts});
  const PAGE = 40, AUTO_MS = 5 * 60 * 1000, CHECK_MS = 3000;
  const TAGS = ["earnings", "analyst", "deal", "legal", "capital", "people", "risk", "halt", "regulatory", "macro"];

  const style = document.createElement("style");
  style.textContent = `
.nw{display:flex;flex-direction:column;gap:12px}
.nw-bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.nw-bar .nw-when{font-size:12px;color:var(--muted);flex:1}
.nw h3{font-size:12px;text-transform:uppercase;letter-spacing:.05em;margin:0 0 6px;color:var(--muted)}
.nw-box{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px}
.nw-strip{display:flex;flex-wrap:wrap;gap:6px}
.nw-earn{border:1px solid var(--line);border-radius:10px;padding:5px 9px;background:var(--bg);font-size:13px}
.nw-earn.soon{border-color:var(--warn);background:color-mix(in srgb,var(--warn) 12%,transparent)}
.nw-earn b{margin-right:5px}.nw-earn small{display:block;color:var(--muted);font-size:11.5px}
.nw-move{border-radius:999px;padding:2px 9px;background:var(--bg);border:1px solid var(--line);font-size:12.5px;font-variant-numeric:tabular-nums}
.nw-move.big{border-width:2px}.nw-up{color:var(--buy)}.nw-down{color:var(--sell)}
.nw-filters{display:flex;flex-wrap:wrap;gap:5px;align-items:center}
.nw-chip{border-radius:999px;padding:3px 10px;font-size:12px}
.nw-chip[aria-pressed="true"]{background:var(--accent);color:var(--accent-ink);border-color:var(--accent);font-weight:650}
.nw-filters input[type=search]{flex:1 1 180px}
.nw-list{display:flex;flex-direction:column;gap:8px}
.nw-item{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px}
.nw-item.filing{border-left:4px solid var(--accent)}.nw-item.important{border-left:4px solid var(--warn)}
.nw-meta{display:flex;flex-wrap:wrap;gap:3px 9px;font-size:11.5px;color:var(--muted);margin-bottom:3px}
.nw-tk{font-weight:700;color:var(--ink)}
.nw-tg{font-size:10.5px;text-transform:uppercase;letter-spacing:.04em;border-radius:6px;padding:0 6px;background:var(--soft);color:var(--ink)}
.nw-title{font-size:14.5px;font-weight:650;text-decoration:none;color:var(--ink)}
.nw-title:hover{color:var(--accent);text-decoration:underline}
.nw-sum{margin:3px 0 0;color:var(--muted);font-size:12.5px}
.nw-empty{color:var(--muted);font-size:13px}.nw-note{color:var(--warn);font-size:12.5px;margin:0}`;
  document.head.appendChild(style);

  function ago(iso) {
    if (!iso) return "";
    const m = Math.round((Date.now() - new Date(iso)) / 60000);
    if (m < 60) return m <= 1 ? "just now" : m + " min ago";
    if (m < 1440) return Math.round(m / 60) + " h ago";
    return Math.round(m / 1440) + " d ago";
  }

  function earnings(list) {
    if (!list.length) return '<span class="nw-empty">No upcoming earnings dates found for your tickers.</span>';
    return list.map((e) => {
      const d = ny(e.date, {weekday: "short", month: "short", day: "numeric"});
      const hr = Number(ny(e.date, {hour: "numeric", hour12: false}));
      const when = hr >= 16 ? "after close" : hr <= 9 ? "before open" : "";
      const days = e.days === 0 ? "today" : e.days === 1 ? "tomorrow" : `in ${e.days} days`;
      return `<div class="nw-earn ${e.soon ? "soon" : ""}"><b>${esc(e.symbol)}</b>${esc(d)} ${esc(when)} · ${esc(days)}${e.estimate ? " (estimated)" : ""}
        ${e.soon ? "<small>Options blocked through this date: they price in the move, then drop (IV crush).</small>" : ""}</div>`;
    }).join("");
  }

  /** When this was read. A saved copy always says its day and age, so it can't pass for a new one. */
  function readAt(d) {
    if (!d.saved) return "Updated " + ny(d.built, {hour: "numeric", minute: "2-digit"}) + " NY" + (d.cached ? " (cached)" : "") + (d.refreshing ? " · getting newer news…" : "");
    return "Saved copy from " + ny(d.built, {weekday: "short", hour: "numeric", minute: "2-digit"}) + " NY, " + ago(d.built) +
      (d.refreshing ? " · getting newer news…" : " · couldn't get newer news; Refresh tries again");
  }

  function moves(list) {
    if (!list.length) return '<span class="nw-empty">No prices.</span>';
    return list.slice().sort((a, b) => Math.abs(b.pct) - Math.abs(a.pct)).map((m) =>
      `<span class="nw-move ${m.moving ? "big" : ""} ${m.pct >= 0 ? "nw-up" : "nw-down"}" title="$${esc(m.price)} vs $${esc(m.prev_close)}">
        <b>${esc(m.ticker)}</b> ${m.pct >= 0 ? "+" : ""}${Number(m.pct).toFixed(2)}%</span>`).join("");
  }

  function mount(root) {
    root.innerHTML = `<div class="nw">
      <div class="nw-bar"><span class="nw-when" data-n="when">loading…</span><button type="button" data-n="refresh">Refresh</button></div>
      <section class="nw-box"><h3>Earnings ahead</h3><div class="nw-strip" data-n="earn"><span class="nw-empty">loading…</span></div></section>
      <section class="nw-box"><h3>From yesterday's close</h3><div class="nw-strip" data-n="moves"><span class="nw-empty">loading…</span></div></section>
      <section><h3>Headlines and filings, last 72 hours</h3>
        <div class="nw-filters" data-n="tks" role="group" aria-label="Ticker"></div>
        <div class="nw-filters" data-n="tgs" role="group" aria-label="Topic" style="margin-top:5px"></div>
        <div class="nw-filters" style="margin-top:5px"><input type="search" data-n="q" placeholder="Search headlines" aria-label="Search headlines">
          <label class="small"><input type="checkbox" data-n="named" checked> Only stories that name the stock</label></div>
        <div data-n="notes"></div>
        <div class="nw-list" data-n="list" style="margin-top:8px"></div></section></div>`;
    const el = (n) => root.querySelector(`[data-n="${n}"]`);
    let data = null, ticker = "ALL", tag = "ALL", shown = PAGE, busy = false, check = null;

    const pool = () => data.items.filter((i) => !el("named").checked || i.relevant !== false);
    function filtered() {
      const q = el("q").value.trim().toLowerCase();
      return pool().filter((i) =>
        (ticker === "ALL" || i.tickers.includes(ticker)) &&
        (tag === "ALL" || (tag === "filing" ? i.kind !== "headline" : i.tags.includes(tag))) &&
        (!q || (i.title + " " + i.summary).toLowerCase().includes(q)));
    }
    function chips(box, values, current, attr) {
      box.innerHTML = values.map(([v, label]) =>
        `<button type="button" class="nw-chip" data-${attr}="${esc(v)}" aria-pressed="${v === current}">${esc(label)}</button>`).join("");
    }
    function item(i) {
      const link = safe(i.link), cls = i.important ? "important" : i.kind !== "headline" ? "filing" : "";
      const title = link ? `<a class="nw-title" href="${esc(link)}" target="_blank" rel="noopener noreferrer">${esc(i.title)}</a>`
        : `<span class="nw-title">${esc(i.title)}</span>`;
      return `<article class="nw-item ${cls}"><div class="nw-meta"><span>${esc(ago(i.time))}</span>
        <span>${i.time ? esc(ny(i.time, {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"})) + " NY" : ""}</span>
        <span>${esc(i.source)}${i.important ? " · important filing" : ""}</span>
        ${i.tickers.map((t) => `<span class="nw-tk">${esc(t)}</span>`).join("")}
        ${i.tags.map((t) => `<span class="nw-tg">${esc(t)}</span>`).join("")}</div>
        ${title}${i.summary ? `<p class="nw-sum">${esc(i.summary)}</p>` : ""}</article>`;
    }
    function renderList() {
      const rows = filtered();
      el("list").innerHTML = rows.length
        ? rows.slice(0, shown).map(item).join("") + (rows.length > shown ? `<button type="button" data-more="1">Show more (${rows.length - shown} left)</button>` : "")
        : '<p class="nw-empty">Nothing matches. Try All.</p>';
    }
    function render() {
      el("when").textContent = readAt(data);
      el("earn").innerHTML = earnings(data.earnings || []);
      el("moves").innerHTML = data.saved ? `<span class="nw-empty">${data.refreshing ? "Getting current prices…" : "No current prices."}</span>` : moves(data.moves || []);
      const items = pool(), counts = {};
      items.forEach((i) => i.tickers.forEach((t) => { counts[t] = (counts[t] || 0) + 1; }));
      chips(el("tks"), [["ALL", `All (${items.length})`]].concat(
        data.tickers.map((t) => [t.symbol, `${t.symbol}${t.source === "market" ? " · market" : ""} (${counts[t.symbol] || 0})`])), ticker, "nwtk");
      const used = TAGS.filter((t) => data.items.some((i) => i.tags.includes(t)));
      chips(el("tgs"), [["ALL", "All topics"], ["filing", "SEC filings"]].concat(used.map((t) => [t, t])), tag, "nwtg");
      el("notes").innerHTML = (data.notes || []).map((n) => `<p class="nw-note">${esc(n)}</p>`).join("");
      renderList();
    }
    async function load(refresh) {
      if (busy) return;
      busy = true; el("refresh").disabled = true;
      try {
        const r = await fetch("/api/news" + (refresh ? "?refresh=1" : ""));
        const d = await r.json();
        if (!r.ok || d.error) throw new Error(d.error || (r.status === 404 ? "restart the app to load the news page" : "news unavailable"));
        data = d; render();
        clearTimeout(check);
        if (d.refreshing) check = setTimeout(() => load(false), CHECK_MS);   // cheap: reads the saved file, asks no feed
      } catch (e) {
        el("when").textContent = "Couldn't load news: " + e.message;
      } finally {
        busy = false; el("refresh").disabled = false;
      }
    }
    root.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b || !root.contains(b)) return;
      if (b.dataset.n === "refresh") return load(true);
      if (b.dataset.more) { shown += PAGE; return renderList(); }
      if (b.dataset.nwtk) { ticker = b.dataset.nwtk; shown = PAGE; return render(); }
      if (b.dataset.nwtg) { tag = b.dataset.nwtg; shown = PAGE; return render(); }
    });
    el("named").addEventListener("change", () => { if (data) { shown = PAGE; render(); } });
    el("q").addEventListener("input", () => { if (data) { shown = PAGE; renderList(); } });
    load(false);
    setInterval(() => { if (!document.hidden && root.offsetParent !== null) load(false); }, AUTO_MS);
    return {reload: () => load(false)};
  }

  window.News = {mount};
})();
