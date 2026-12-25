// Live Desk extras: per-stock context chips (relative volume, strength vs SPY/QQQ, expected move, IV rank),
// the live card for each option you hold (profit now, progress to the next sell step, stop, time left),
// the "I bought this" / "Sold" / "Skip it" forms, and keyboard shortcuts. Information only: no orders.
"use strict";
(function () {
  const CONTEXT_MS = 60000, HELD_MS = 15000, SECTORS_MS = 120000, SPIKE_RVOL = 2;
  const TOKEN = window.TT_TOKEN || "";
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const money = (v) => v == null || !isFinite(v) ? "–" : (v < 0 ? "−$" : "$") + Math.abs(v).toFixed(2);
  const signed = (v, d = 1) => v == null ? "–" : (v > 0 ? "+" : "") + Number(v).toFixed(d);
  let mktGamma = null;
  let ctx = {}, ctxAt = 0, ctxBusy = false, held = [], heldErr = "", onChange = () => {};

  async function post(path, body) {
    const r = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json", "X-Token": TOKEN}, body: JSON.stringify(body)});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || "Not saved");
    return d;
  }

  // ---------------------------------------------------------------- context chips
  async function loadContext(symbols) {
    if (ctxBusy || !symbols.length || Date.now() - ctxAt < CONTEXT_MS) return;
    ctxBusy = true;
    try {
      const r = await SlowReads.get("/api/desk-context?symbols=" + encodeURIComponent(symbols.join(",")), SlowReads.BACKGROUND);
      if (r.ok) { const d = await r.json(); ctx = d.stocks || {}; mktGamma = d.gamma || null; ctxAt = Date.now(); onChange(); drawStrip(); }
    } catch (e) { /* the chips just stay as they were */ } finally { ctxBusy = false; }
  }
  function chips(sym) {
    const c = ctx[sym];
    if (!c) return "";
    const out = [];
    if (c.rvol) out.push(`<span class="cx cx-${c.rvol.rvol >= 1.5 ? "hot" : c.rvol.rvol <= 0.7 ? "cold" : ""}" title="Volume so far today vs the last ${c.rvol.days} sessions at this time">RVOL ${c.rvol.rvol.toFixed(1)}× ${esc(c.rvol.word)}</span>`);
    if (c.rs) out.push(`<span class="cx ${c.rs.vs_spy > 0.3 ? "cx-up" : c.rs.vs_spy < -0.3 ? "cx-down" : ""}" title="Today's % change minus SPY's and QQQ's">vs SPY ${signed(c.rs.vs_spy, 2)} · QQQ ${signed(c.rs.vs_qqq, 2)}</span>`);
    const em = c.expected_move;
    const stale = c.live === false ? " · last quotes" : "";
    if (em) out.push(`<span class="cx${stale ? " cx-cold" : ""}" title="At-the-money straddle for the ${esc(c.expiry)} expiry: the move the options price in">±${money(em.move)} (${em.pct}%) by ${esc((c.expiry || "").slice(5).replace("-", "/"))} · ${money(em.low)}–${money(em.high)}${stale}</span>`);
    const ir = c.iv_rank;
    if (ir && ir.iv != null) out.push(`<span class="cx ${ir.rank >= 60 ? "cx-warn" : ""}" title="Where today's at-the-money IV sits in its own history">IV ${ir.iv}%${ir.rank == null ? " · rank " + esc(ir.word) : " · rank " + ir.rank + " (" + esc(ir.word) + ")"}</span>`);
    const t = c.trend15;
    if (t) out.push(`<span class="cx ${t.side === "up" ? "cx-up" : "cx-down"}" title="Last finished 15-minute close $${t.close} vs its 20-bar average $${t.avg}. A call wants up, a put wants down.">15m ${t.side === "up" ? "▲ up" : "▼ down"}</span>`);
    const g = c.gamma, d = c.day_type;
    if (g) out.push(gammaChip(g, d));
    if (d) out.push(`<span class="cx ${d.type === "trend" ? "cx-up" : d.type === "chop" ? "cx-warn" : ""}" title="First hour's range ${d.range_x}× the last ${d.days} days' · crossed VWAP ${d.crosses} times today">${d.type === "trend" ? "TREND DAY" : d.type === "chop" ? "CHOP DAY · skip or size down" : "normal day"}</span>`);
    if (c.rvol && c.rvol.rvol >= SPIKE_RVOL) out.unshift(`<span class="cx cx-spike" title="Trading at ${c.rvol.rvol.toFixed(1)}× its usual volume for this time of day">VOLUME SPIKE ${c.rvol.rvol.toFixed(1)}×</span>`);
    return out.length ? `<div class="cxs">${out.join("")}</div>` : "";
  }

  /** Dealer gamma side, read together with the trend/chop chip: pin + chop says sit out, runs + trend says moves extend. */
  function gammaChip(g, d, prefix = "") {
    const pos = g.regime === "positive";
    const both = d && pos && d.type === "chop" ? " · pin + chop: skip or size down"
      : d && !pos && d.type === "trend" ? " · moves can run" : "";
    const flip = g.to_flip_pct == null ? "" : ` · flip ${signed(g.to_flip_pct, 2)}%`;
    return `<span class="cx ${pos ? "" : "cx-warn"}${g.state === "stale" ? " cx-cold" : ""}" title="Estimated from open interest (once a day). Above the flip dealer hedging tends to damp moves; below it, moves tend to run.${g.state === "stale" ? " Last session's levels." : ""}">${prefix}${pos ? "+γ pin" : "−γ runs"}${flip}${both}</span>`;
  }

  // ---------------------------------------------------------------- focus mode while holding
  let focusOff = false;
  try { focusOff = localStorage.getItem("tt-focus-off") === "1"; } catch (e) { /* storage blocked: focus stays on */ }
  /** While you hold an option, show only that stock's card (its chart, stop and next step); the rest wait. */
  function focus(box) {
    const syms = new Set(held.map((p) => p.symbol)), on = syms.size > 0 && !focusOff;
    document.body.classList.toggle("focus", on);
    box.querySelectorAll("article.ag").forEach((a) => { a.hidden = on && !syms.has(a.dataset.sym); });
    const b = document.getElementById("focusBtn");
    if (b) { b.hidden = !syms.size; b.textContent = on ? "Show all stocks" : "Focus on what I hold"; }
  }
  function toggleFocus() {
    focusOff = !focusOff;
    try { localStorage.setItem("tt-focus-off", focusOff ? "1" : "0"); } catch (e) { /* fine */ }
    const box = document.getElementById("agents");
    if (box) focus(box);
  }

  // ---------------------------------------------------------------- sectors and volume spikes (top strip)
  let sectors = null, sectorsAt = 0;
  async function loadSectors() {
    if (Date.now() - sectorsAt < SECTORS_MS) return;
    sectorsAt = Date.now();
    try { const r = await SlowReads.get("/api/sectors", SlowReads.NORMAL); if (r.ok) sectors = await r.json(); } catch (e) { /* keep the last strip */ }
    drawStrip();
  }
  function spikes() {
    return Object.values(ctx).filter((c) => c.rvol && c.rvol.rvol >= SPIKE_RVOL).sort((a, b) => b.rvol.rvol - a.rvol.rvol);
  }
  function drawStrip() {
    const box = document.getElementById("sectors");
    if (!box) return;
    const rows = (sectors && sectors.sectors) || [], sp = spikes();
    box.hidden = !rows.length && !sp.length && !mktGamma;
    const gm = mktGamma ? `<span class="sec-h">SPY GAMMA</span>${gammaChip(mktGamma, null)}` : "";
    const sec = rows.map((r) => {
      const v = r.vs_spy == null ? r.change_pct : r.vs_spy;
      return `<span class="sec ${v > 0.3 ? "up" : v < -0.3 ? "down" : ""}" title="${esc(r.symbol)} ${signed(r.change_pct, 2)}% today${r.vs_spy == null ? "" : ", " + signed(r.vs_spy, 2) + " vs SPY"}">${esc(r.name)} <b class="num">${signed(v, 1)}</b></span>`;
    }).join("");
    box.innerHTML = gm + (rows.length ? `<span class="sec-h">SECTORS vs SPY${sectors.spy == null ? "" : " (SPY " + signed(sectors.spy, 2) + "%)"}</span>${sec}` : "") +
      (sp.length ? `<span class="sec-h spike">VOLUME SPIKES</span>` + sp.map((c) => `<span class="sec spike"><b>${esc(c.symbol)}</b> ${c.rvol.rvol.toFixed(1)}×</span>`).join("") : "");
  }

  // ---------------------------------------------------------------- the options you hold
  async function loadHeld() {
    try {
      const r = await fetch("/api/held-options", {cache: "no-store"});
      const d = await r.json();
      held = d.held || []; heldErr = r.ok ? "" : d.error || "";
    } catch (e) { heldErr = "Tracker not responding"; }
    drawHeld();
  }
  function mins(n) { return n >= 60 ? Math.floor(n / 60) + "h " + (n % 60) + "m" : n + "m"; }
  function heldCard(p) {
    const up = (p.pnl_pct || 0) >= 0, nxt = p.next;
    const prog = p.progress == null ? null : Math.round(p.progress * 100);
    const warn = p.hit_stop ? `<div class="hd-alert">At or under your stop (${money(p.stop_px)}): sell it.</div>`
      : p.minutes_left <= 10 ? `<div class="hd-alert">${p.minutes_left ? mins(p.minutes_left) + " to flat-by: get out." : "Past flat-by: sell what's left."}</div>`
      : nxt && p.mark != null && p.mark >= nxt.at_px ? `<div class="hd-alert ok">Sell ${nxt.sell_qty || "some"} now: it reached ${money(nxt.at_px)} (+${nxt.pct}%).</div>` : "";
    return `<article class="hd ${p.hit_stop ? "hd-stop" : up ? "hd-up" : "hd-down"}">
      <div class="hd-h"><b>${esc(p.label)}</b><span class="ag-role">HOLDING ${p.qty_left} of ${p.qty_start}</span>
        <span class="hd-pnl num ${up ? "up" : "down"}">${p.pnl_pct == null ? "no price" : signed(p.pnl_pct) + "% · " + money(p.pnl_usd)}</span></div>
      <div class="hd-row num"><span>paid ${money(p.entry)}</span><span title="What selling now would get">now bid ${p.mark == null ? "–" : money(p.mark)}</span>
        <span>stop <b class="down">${money(p.stop_px)}</b> <i>${esc(p.stop_why)}</i></span><span>⏱ ${mins(p.minutes_left)} to flat-by</span></div>
      ${nxt ? `<div class="hd-bar" title="From what you paid to the next sell step"><i style="width:${prog || 0}%"></i></div>
        <div class="hd-next">Next: sell ${nxt.sell_qty || "some"} at <b class="num">${money(nxt.at_px)}</b> (+${nxt.pct}%) · ${prog == null ? "" : prog + "% of the way"}</div>`
        : `<div class="hd-next">All sell steps done: trail the rest under the stop.</div>`}
      <div class="hd-ms num">${(p.milestones || []).map((m) => `<span class="${m.hit ? "hit" : ""}" title="+${m.pct}% ${m.hit ? "reached" : "not reached"}">${m.hit ? "●" : "○"} +${m.pct}%</span>`).join("")}
        <span>best ${p.best_pct == null ? "–" : signed(p.best_pct) + "%"}</span><span>in trade ${p.held_min == null ? "–" : mins(p.held_min)}</span></div>
      ${p.pace ? `<div class="hd-pace ${esc(p.pace.tone)}"><b>${esc(p.pace.tag)}</b> ${esc(p.pace.text)}</div>` : ""}
      ${p.realized ? `<div class="hd-next">Banked so far: <b class="num ${p.realized >= 0 ? "up" : "down"}">${money(p.realized)}</b></div>` : ""}
      ${warn}
      <div class="hd-act"><button data-sold="${esc(p.id)}" data-next="${nxt ? nxt.sell_qty || "" : ""}" data-px="${p.mark || ""}">I sold some</button>
        <button data-remove="${esc(p.id)}" class="ghost">Remove (entered by mistake)</button></div></article>`;
  }
  function drawHeld() {
    const box = document.getElementById("held");
    if (!box) return;
    box.hidden = !held.length && !heldErr;
    box.innerHTML = heldErr ? `<div class="banner">${esc(heldErr)}</div>` : held.map(heldCard).join("");
    const ag = document.getElementById("agents");
    if (ag) focus(ag);
  }

  // ---------------------------------------------------------------- forms (in a dialog, so the 1-second redraw can't wipe them)
  function form(title, fields, submit) {
    const d = document.getElementById("dxForm");
    d.innerHTML = `<form method="dialog"><h2>${esc(title)}</h2>${fields}
      <p class="dx-err" role="alert"></p><div class="dx-btns"><button value="cancel" type="button" data-cancel>Cancel</button><button class="primary" value="ok">Save</button></div></form>`;
    const f = d.querySelector("form");
    f.querySelector("[data-cancel]").onclick = () => d.close();
    f.onsubmit = async (ev) => {
      ev.preventDefault();
      try { await submit(new FormData(f)); d.close(); loadHeld(); }
      catch (e) { f.querySelector(".dx-err").textContent = e.message; }
    };
    d.showModal();
    const first = f.querySelector("input");
    if (first) first.focus();
  }
  const field = (name, label, value, attrs) => `<label>${esc(label)} <input name="${name}" value="${esc(value == null ? "" : value)}" ${attrs || ""}></label>`;

  function bought(o, sym, stockAt) {
    form(`I bought ${o.label}`, field("qty", "Contracts", o.qty || 1, 'type="number" min="1" max="99" step="1" required') +
      field("price", "Price paid per share", o.price, 'type="number" min="0.01" step="0.01" required') +
      field("why", "Why this trade? (one line)", "", 'maxlength="120" required placeholder="e.g. clean break over the range high on 2× volume"') +
      `<p class="small">From your Robinhood fill. The desk then shows profit, the next sell step, the stop and time left.</p>`,
      (fd) => post("/api/held-option", {op: "add", symbol: sym, contract: o.contract, kind: o.kind, expiry: o.expiry,
        strike: o.strike, label: o.label, qty: fd.get("qty"), price: fd.get("price"), stock_at: stockAt, why: fd.get("why")}));
  }
  const grades = () => `<fieldset class="dx-grade"><legend>If this closes the trade: how well did you follow your plan?</legend>` +
    [["A", "A · to plan"], ["B", "B · small slip"], ["C", "C · broke a rule"]].map(([v, t]) =>
      `<label><input type="radio" name="grade" value="${v}"> ${t}</label>`).join("") + `</fieldset>`;
  function sold(id, qty, px) {
    form("I sold some", field("qty", "Contracts sold", qty, 'type="number" min="1" max="99" step="1" required') +
      field("price", "Price per share", px, 'type="number" min="0.01" step="0.01" required') + grades() +
      `<p class="small">When the last contract is sold, the trade goes into your journal with your reason and grade.</p>`,
      (fd) => post("/api/held-option", {op: "sell", id, qty: fd.get("qty"), price: fd.get("price"), grade: fd.get("grade") || ""}));
  }
  function skip(sym, side, price, level) {
    form(`Skip ${sym} ${side.toUpperCase()}`, field("reason", "Why are you skipping it?", "", 'maxlength="120" placeholder="e.g. too late, spread too wide, news"') +
      `<p class="small">Saved with the price now. "My results" in the tracker later shows what the stock did after.</p>`,
      (fd) => post("/api/skip", {symbol: sym, side, price, level, reason: fd.get("reason")}));
  }

  // ---------------------------------------------------------------- strike chooser
  async function compareStrikes(sym, kind) {
    const d = document.getElementById("dxForm");
    d.innerHTML = `<form method="dialog"><h2>${esc(sym)} ${esc(kind)}s: which strike?</h2><div class="sx">Loading…</div>
      <div class="dx-btns"><button class="primary" value="ok">Close</button></div></form>`;
    d.showModal();
    let r;
    try { const res = await fetch(`/api/strikes?symbol=${encodeURIComponent(sym)}&kind=${encodeURIComponent(kind)}&out=${window.DeskOpts ? DeskOpts.daysOut() : "0"}`, {cache: "no-store"}); r = await res.json(); }
    catch (e) { r = {error: "Tracker not responding"}; }
    d.querySelector(".sx").innerHTML = r.error ? `<p class="dx-err">${esc(r.error)}</p>` : strikeTable(r);
  }
  function strikeTable(r) {
    if (!r.rows.length) return `<p class="small">No contracts near delta 0.35 / 0.50 / 0.65 with a usable price.</p>`;
    const word = {0.35: "cheaper, further out", 0.5: "at the money", 0.65: "in the money"};
    const cell = (x) => `<td class="num">${x}</td>`;
    return `<p class="small">Stock ${money(r.spot)} · expires ${esc(r.expiry)} · if the stock moves ${r.move_pct}% your way (before time decay):</p>
      <table class="sx-t"><thead><tr><th></th>${r.rows.map((x) => `<th>Δ ${Math.abs(x.delta).toFixed(2)}<i>${esc(word[x.target] || "")}</i></th>`).join("")}</tr></thead><tbody>
      <tr><td>Strike</td>${r.rows.map((x) => cell("$" + x.strike)).join("")}</tr>
      <tr><td>Price (mid)</td>${r.rows.map((x) => cell(money(x.mid))).join("")}</tr>
      <tr><td>Contracts that fit</td>${r.rows.map((x) => cell(`<b>${x.qty}</b>`)).join("")}</tr>
      <tr><td>Cost · lose at stop</td>${r.rows.map((x) => cell(`$${x.cost.toFixed(0)} · $${x.risk.toFixed(0)}`)).join("")}</tr>
      <tr><td>Gain on a ${r.move_pct}% move</td>${r.rows.map((x) => cell(`$${x.move_total.toFixed(0)} (+${x.move_pct}%)`)).join("")}</tr>
      <tr><td>Spread · open contracts</td>${r.rows.map((x) => cell(`${x.spread_pct == null ? "no bid/ask" : x.spread_pct + "%"} · ${x.oi}`)).join("")}</tr>
      </tbody></table><p class="small">Lower delta = cheaper and more contracts, but it needs a bigger move and loses value faster.</p>`;
  }

  document.addEventListener("click", async (ev) => {
    const cmp = ev.target.closest("[data-strikes]");
    if (cmp) { compareStrikes(cmp.dataset.strikes, cmp.dataset.kind); return; }
    const b = ev.target.closest("[data-bought],[data-sold],[data-remove],[data-skip]");
    if (!b) return;
    if (b.dataset.bought) bought(JSON.parse(b.dataset.bought), b.dataset.sym, b.dataset.stock ? +b.dataset.stock : null);
    else if (b.dataset.sold) sold(b.dataset.sold, b.dataset.next, b.dataset.px);
    else if (b.dataset.skip) skip(b.dataset.skip, b.dataset.side, +b.dataset.price, b.dataset.level ? +b.dataset.level : null);
    else if (b.dataset.remove && window.confirm("Remove this position from the desk? (Your Robinhood account is not touched.)")) {
      try { await post("/api/held-option", {op: "remove", id: b.dataset.remove}); } catch (e) { window.alert(e.message); }
      loadHeld();
    }
  });

  /** The "I bought this" button under an option row. */
  function boughtButton(sym, o, buyPx, stockNow, label) {
    if (!o || !o.contract) return "";
    const data = {contract: o.contract, kind: o.kind, expiry: o.expiry, strike: o.strike, label, qty: o.qty, price: buyPx};
    return `<button class="ox-bought" data-bought="${esc(JSON.stringify(data))}" data-sym="${esc(sym)}" data-stock="${stockNow == null ? "" : stockNow}">I bought this</button>`;
  }
  /** "Skip it" on a card that says BUY CALL or BUY PUT. */
  function skipButton(a, shown) {
    const side = shown === "BUY PUT" ? "put" : shown === "BUY" ? "call" : null;
    if (!side || a.price == null) return "";
    const lvl = side === "put" ? a.put_level : a.level;
    return `<button class="ag-skip" data-skip="${esc(a.symbol)}" data-side="${side}" data-price="${a.price}" data-level="${lvl == null ? "" : lvl}">Skip it</button>`;
  }

  window.DeskExtra = {
    start(redraw) {
      onChange = redraw; loadHeld(); setInterval(loadHeld, HELD_MS);
      loadSectors(); setInterval(loadSectors, SECTORS_MS / 4);
    },
    held: () => held, focus, toggleFocus,
    context: loadContext, chips, boughtButton, skipButton,
  };
})();
