// Live Desk options box: for each stock, the call and the put the options card would pick, with the stock trigger,
// the option buy limit, take-profit sell price and stop-loss price. Yahoo's option prices lag, so between reads the
// option price is estimated from the live stock price with the contract's delta (≈). Information only: no orders.
"use strict";
(function () {
  const REFRESH_MS = 60000, MIN_PX = 0.05, WIDE_SPREAD_PCT = 10;
  const by = {};   // symbol -> {data, at, busy, err}
  /** The expiry switch (shared with the new Desk): "0" next expiry, "3" / "7" the first at least that many days out. */
  function daysOut() { try { const v = JSON.parse(localStorage.getItem("tt-daysOut")); return ["0", "3", "7"].includes(v) ? v : "0"; } catch (e) { return "0"; } }
  function setDaysOut(v) {
    if (!["0", "3", "7"].includes(v)) return;
    try { localStorage.setItem("tt-daysOut", JSON.stringify(v)); } catch (e) { /* private window */ }
    if (!demoOn) Object.keys(by).forEach((k) => delete by[k]);   // re-read with the new expiry (the demo keeps its own)
  }
  let demoOn = false;   // while the demo runs, a real read that lands late must not replace its made-up contracts
  const r2 = (v) => Math.round(v * 100) / 100;
  const money = (v) => v == null || !isFinite(v) ? "–" : "$" + Number(v).toFixed(2);
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  async function load(sym, onDone) {
    const c = by[sym] || (by[sym] = {data: null, at: 0});
    if (c.busy) return;
    c.busy = true;
    try {
      const want = daysOut();
      const r = await SlowReads.get("/api/desk-options?symbol=" + encodeURIComponent(sym) + "&out=" + want, SlowReads.NORMAL);
      const body = await r.json();
      if (demoOn || want !== daysOut()) return;   // the switch moved while this was loading
      by[sym] = r.ok ? {data: body, at: Date.now(), err: ""} : {...c, at: Date.now(), err: body.error || "Options unavailable"};
    } catch (e) {
      if (demoOn) return;
      by[sym] = {...c, at: Date.now(), err: "Tracker not responding"};
    } finally {
      if (by[sym]) by[sym].busy = false;
    }
    if (onDone) onDone();
  }

  /** Load each stock's options once a minute, staggered so they don't all ask at once. */
  function refresh(symbols, onDone) {
    symbols.forEach((sym, k) => {
      const c = by[sym];
      if (!c) setTimeout(() => load(sym, onDone), k * 400);
      else if (!c.busy && Date.now() - c.at > REFRESH_MS) load(sym, onDone);
    });
  }

  /** The option's price if the stock were at `stockPx`: the card's price moved by delta (a straight-line estimate). */
  function priceAt(o, stockPx) {
    if (o.limit == null) return null;
    if (o.delta == null || o.stock_at == null || stockPx == null) return o.limit;
    return Math.max(MIN_PX, r2(o.limit + o.delta * (stockPx - o.stock_at)));
  }

  /**
   * One side (call or put): the buy price is the estimate at the stock trigger before it fires, and the live
   * estimate once it has; take profit, the later sell steps and the stop are your option exits off that price.
   */
  function side(o, trigger, fired, stockNow) {
    const tp = (o.exits || {}).take_profit_pct ?? 30, sl = (o.exits || {}).stop_pct ?? 15;
    const buy = fired || trigger == null ? priceAt(o, stockNow) : priceAt(o, trigger);
    const steps = (o.ladder || []).slice(1).map((r) => ({pct: r.pct, px: buy == null ? null : r2(buy * (1 + r.pct / 100))}));
    return {buy, sell: buy == null ? null : r2(buy * (1 + tp / 100)), stop: buy == null ? null : r2(buy * (1 - sl / 100)),
      now: priceAt(o, stockNow), tp, sl, steps};
  }

  function label(o, sym) {
    if (!o.contract) return "";
    const d = new Date(o.expiry + "T12:00:00");
    return `${sym} ${MON[d.getMonth()]} ${d.getDate()} ${+o.strike}${o.kind === "put" ? "P" : "C"}`;
  }

  /** Spread (warn when wide), time decay per hour and IV for the picked contract. */
  function meta(o) {
    const bits = [];
    if (o.spread_pct != null) {
      const wide = o.spread_pct > WIDE_SPREAD_PCT;
      bits.push(`<span class="${wide ? "ox-wide" : ""}" title="Bid ${money(o.bid)} / ask ${money(o.ask)}: what you lose just getting in and out">spread ${o.spread_pct}%${wide ? " ⚠ wide: use a limit at the mid" : ""}</span>`);
    } else bits.push(`<span class="ox-wide" title="Yahoo shows no live bid/ask for this contract">no live bid/ask</span>`);
    if (o.theta_hour != null) bits.push(`<span title="Time decay alone, per contract (theta is per calendar day ÷ 24)">decay ${o.theta_hour < 0 ? "−" : ""}${money(Math.abs(o.theta_hour))}/hr</span>`);
    if (o.iv != null) bits.push(`<span>IV ${o.iv}%</span>`);
    return `<div class="ox-meta num">${bits.join(" · ")}</div>`;
  }

  /** How many contracts your max cost and max loss allow at this buy price with the % stop. */
  function count(buy, sl, lim) {
    if (buy == null || !lim || !lim.max_order) return null;
    const each = buy * 100, byCash = Math.floor((lim.max_order + 0.005) / each);
    const byLoss = lim.max_loss ? Math.floor((lim.max_loss + 0.005) / (each * sl / 100)) : byCash;
    const n = Math.max(0, Math.min(byCash, byLoss));
    return {n, cost: n * each, risk: n * each * sl / 100, cap: byLoss < byCash ? "loss" : "cost"};
  }
  function countLine(c, lim) {
    if (!c) return "";
    if (!c.n) return `<div class="ox-qty off">0 contracts fit: one costs more than your $${lim.max_order.toFixed(0)} cap</div>`;
    return `<div class="ox-qty" title="Capped by your max ${c.cap === "loss" ? "loss of $" + lim.max_loss.toFixed(0) + " a trade" : "cost of $" + lim.max_order.toFixed(0) + " a trade"}">` +
      `Buy <b class="num">${c.n}</b> contract${c.n > 1 ? "s" : ""} · cost <b class="num">$${c.cost.toFixed(0)}</b> · lose <b class="num">$${c.risk.toFixed(0)}</b> at the stop</div>`;
  }

  function row(sym, o, cfg) {
    const head = `<span class="ox-k">${cfg.arrow} ${cfg.name}</span>`;
    if (!o || !o.contract) {
      const why = o && o.reasons && o.reasons[0] ? o.reasons[0] : "No contract with a usable price.";
      return `<div class="ox-row ox-${cfg.cls} off">${head}<span class="ox-why">${esc(why)}</span></div>`;
    }
    const s = side(o, cfg.trigger, cfg.fired, cfg.stockNow);
    const chip = (cls, lab, v, sub) => `<div class="pc ${cls}"><span>${lab}</span><b class="num">${money(v)}</b>${sub ? `<i>${sub}</i>` : ""}</div>`;
    const trig = cfg.trigger == null ? "trigger after the opening range" : `trigger: 5-min close ${cfg.op} ${money(cfg.trigger)}`;
    return `<div class="ox-row ox-${cfg.cls} ${cfg.fired ? "fired" : ""}">
      <div class="ox-top">${head}<b class="ox-c">${esc(label(o, sym))}</b><span class="ox-st">${esc(cfg.state)}</span>
        <span class="ox-now">≈ ${money(s.now)} now</span></div>
      <div class="ox-trig">${esc(trig)}${cfg.fired || cfg.trigger == null ? "" : " · buy price is the estimate at the trigger"}</div>
      ${countLine(count(s.buy, s.sl, cfg.limits), cfg.limits)}
      <div class="plan">${chip("pc-limit", "BUY LIMIT ≤", s.buy)}${chip("pc-sell", `SELL (+${s.tp}%)`, s.sell, o.trail_pct ? `half · trail ${o.trail_pct}%` : "")}${chip("pc-stop", `STOP (−${s.sl}%)`, s.stop)}</div>
      ${s.steps.length ? `<div class="ox-trig">then sell ¼ more at ${s.steps.map((r) => `<b class="num">${money(r.px)}</b> (+${r.pct}%)`).join(" · ")}</div>` : ""}
      ${meta(o)}${window.DeskExtra && !demoOn ? DeskExtra.boughtButton(sym, o, s.now, cfg.stockNow, label(o, sym)) +
        `<button class="ox-cmp" data-strikes="${esc(sym)}" data-kind="${esc(o.kind)}">Compare strikes</button>` : ""}</div>`;
  }

  /** The options box for one Live Desk card (stock cards you're watching; held stocks keep their stock plan). */
  function html(a) {
    if (a.role === "held") return "";
    const c = by[a.symbol];
    if (!c || !c.data) {
      return `<div class="ox"><div class="ox-h">OPTIONS</div><div class="ox-why">${esc(c && c.err ? c.err : "Loading calls and puts…")}</div></div>`;
    }
    const d = c.data, o = d.call || d.put || {};
    const live = (d.call && d.call.live_quote) || (d.put && d.put.live_quote);
    const age = Math.round((Date.now() / 1000 - d.at) / 60);
    const exp = o.expiry ? `expires ${o.expiry.slice(5).replace("-", "/")} (${o.dte}d)` : "";
    return `<div class="ox"><div class="ox-h">OPTIONS <span>${esc(exp)}</span>
        <span class="ox-src">${live ? "Yahoo quote" : "last trade (no live bid/ask)"}, read ${age < 1 ? "just now" : age + " min ago"} · ≈ = estimated from the stock</span></div>
      ${row(a.symbol, d.call, {limits: d.limits, name: "CALL", arrow: "▲", cls: "call", op: "over", trigger: a.level, stockNow: a.price,
        fired: a.state === "BUY" || a.state === "CHASE", state: a.state === "BUY" ? "BUY CALL" : a.state === "CROSSING" ? "CROSSING" : "WATCHING"})}
      ${row(a.symbol, d.put, {limits: d.limits, name: "PUT", arrow: "▼", cls: "put", op: "under", trigger: a.put_level, stockNow: a.price,
        fired: a.put_state === "BUY PUT", state: a.put_state || "WATCHING"})}</div>`;
  }

  function demo(sym, card) { demoOn = true; by[sym] = {data: card, at: Date.now(), err: ""}; }
  function clear() { demoOn = false; Object.keys(by).forEach((k) => delete by[k]); }

  window.DeskOpts = {html, refresh, priceAt, side, count, demo, clear, daysOut, setDaysOut};
})();
