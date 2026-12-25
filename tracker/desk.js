// Live Desk: one agent panel per stock, fed by the live watcher (/api/live) once a second.
// BUY and SELL take over the screen until you click "Got it". The demo makes up prices to show it working.
"use strict";
(function () {
  const POLL_MS = 1000, BAR_S = 300, TOAST_MS = 9000;
  const BIG = {GO: {word: "BUY CALL", c: "var(--buy)"}, PUTGO: {word: "BUY PUT", c: "var(--put)"}, SELL: {word: "SELL", c: "var(--sell)"}};
  const TOAST_C = {CROSSING: "var(--cross)", PUTCROSS: "var(--put)", FADED: "var(--warn)", CHASE: "var(--warn)", PMHIGH: "var(--pm)",
    LOCKED: "var(--sell)", PREMARKET: "var(--hold)"};
  const ROLE = {held: "HELD", watch: "WATCH", focus: "FOCUS", plan: "PLAN", callout: "CALLOUT"};
  const ORDER = {BUY: 0, SELL: 0, CROSSING: 1, CHASE: 2, FADED: 3, HOLDING: 4, WATCHING: 5, "RANGE BUILDING": 6, WAITING: 7};
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const money = (v) => v == null ? "–" : "$" + Number(v).toFixed(2);
  const pct = (v) => v == null ? "–" : (v > 0 ? "+" : "") + v.toFixed(2) + "%";

  const DISMISS_GUARD_MS = 1000;   // a double-click must not skip the next BUY/SELL
  if (window.self !== window.top) document.body.classList.add("embedded");   // inside the tracker's Live Desk tab
  let seen = null, lastPx = {}, queue = [], demo = null, snap = null, shownAt = 0;

  // ---------------------------------------------------------------- clock and market phase (New York time)
  function nyParts(nowStr) {
    const [d, t] = nowStr.split(" ");
    const [h, m, s] = t.split(":").map(Number);
    return {date: d, h, m, s, min: h * 60 + m, dow: new Date(d + "T12:00:00").getDay()};
  }
  function phase(p) {
    if (p.dow === 0 || p.dow === 6) return ["CLOSED · WEEKEND", ""];
    if (p.min < 240) return ["CLOSED", ""];
    if (p.min < 570) return ["PRE-MARKET", "warn"];
    if (p.min < 600) return ["OPEN · NO ENTRIES TILL 10:00", "cross"];
    if (p.min < 930) return ["ENTRY WINDOW", "ok"];
    if (p.min < 960) return ["NO NEW ENTRIES", "warn"];
    return ["CLOSED", ""];
  }
  function header(s) {
    const p = nyParts(s.now);
    $("clock").textContent = s.now.slice(11) + " ET";
    const [ph, cls] = phase(p);
    $("phase").textContent = ph; $("phase").className = "pill " + cls;
    const st = (s.stream || {}).state || "off", h = s.health || {};
    const label = {live: "● STREAM LIVE", down: "RECONNECTING…", closed: "STREAM SLEEPING", starting: "STARTING…", demo: "● DEMO STREAM"}[st] || "LIVE ALERTS OFF";
    const stale = st === "live" && h.level === "stale";
    $("stream").textContent = stale ? `● NO PRICES ${h.age_s == null ? "YET" : h.age_s + "s"}` : label + (st === "live" ? " · " + ((s.stream.symbols || []).length) + " STOCKS" : "");
    $("stream").className = "pill " + (stale || st === "down" ? "bad blink" : st === "live" || st === "demo" ? "ok" : "");
    $("stream").title = h.line || "";
    $("events").hidden = !(s.events || []).length;
    $("events").textContent = (s.events || []).map((e) => "⚑ " + e.label).join(" · ");
    $("events").title = (s.events || []).map((e) => e.why).join(" ");
    const y = s.yahoo || {};
    $("delayed").hidden = !y.cooling;
    $("delayed").textContent = y.cooling ? `DATA DELAYED · retry in ${y.seconds_left}s` : "";
    $("delayed").title = y.cooling ? "Yahoo asked us to slow down (" + (y.reason || "busy") + "). Charts and option prices are older than usual." : "";
    const cool = /^Cool-down/.test(s.locked || "");
    $("lock").hidden = !s.locked; $("lock").className = cool ? "pill warn" : "pill bad";
    $("lock").textContent = cool ? "COOL-DOWN · " + (s.locked.match(/until [\d:]+ \(\d+ min\)/) || ["after a loss"])[0] : "LOCKED TODAY";
    $("lock").title = s.locked || "";
    const left = BAR_S - ((p.m * 60 + p.s) % BAR_S);
    $("barClose").innerHTML = p.min >= 570 && p.min < 960 && ph !== "CLOSED · WEEKEND"
      ? `5-min bar closes in <b class="num">${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}</b>` : "";
    return left;
  }

  // ---------------------------------------------------------------- one agent
  function change(a) { return a.price != null && a.prev_close ? (a.price - a.prev_close) / a.prev_close * 100 : null; }

  function thought(a, left) {
    const close = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
    if (a.put_state === "BUY PUT") return `BUY PUT: closed under ${money(a.put_level)} and VWAP. Put limit and stop below. Checklist, then Robinhood.`;
    if (a.put_state === "BREAKING" && a.state !== "BUY") return `Under ${money(a.put_level)} right now. Bar closes in ${close}: puts only on the close.`;
    const pm = a.premarket;
    switch (a.state) {
      case "WAITING": return pm && pm.gap_pct != null
        ? `Pre-market ${pct(pm.gap_pct)}, high ${money(pm.high)}. I start watching at 9:30.`
        : "Waiting for the market. I start watching at 9:30.";
      case "RANGE BUILDING": return a.pm_high ? `Opening range is setting. Watching the pre-market high ${money(a.pm_high)}.` : "Opening range is setting.";
      case "WATCHING": return a.level ? `Waiting for a 5-min close over ${money(a.level)}.` : "Watching.";
      case "CROSSING": return `Over ${money(a.level)} right now. Bar closes in ${close}: buy only on the close.`;
      case "FADED": return `Fell back under ${money(a.level)}. Standing down.`;
      case "BUY": return `BUY. Limit at or under ${money(a.chase_limit)}. Checklist, then Robinhood.`;
      case "CHASE": return `Past the ${money(a.chase_limit)} chase limit. Don't buy it up here.`;
      case "HOLDING": return `Holding. Stop ${money(a.stop)} · target ${money(a.target)}.`;
      case "SELL": return "SELL. Get out in Robinhood.";
      default: return a.headline || "";
    }
  }

  // ---------------------------------------------------------------- your plan numbers for one stock
  const R_SELL_FROM = 1.5, R_TARGET = 2;   // sell between your 1.5R minimum reward and the 2R target the signals use
  const r2 = (v) => Math.round(v * 100) / 100;
  /** Trigger, buy limit, stop and sell range for a card. Held stocks use your saved stop/target. */
  function plan(a) {
    if (a.role === "held") {
      const from = a.entry != null && a.stop != null && a.entry > a.stop ? r2(a.entry + R_SELL_FROM * (a.entry - a.stop)) : null;
      return {entry: a.entry, stop: a.stop, target: a.target, sellFrom: from != null && a.target != null && from < a.target ? from : null};
    }
    const trig = a.level, stop = a.plan_stop;
    const risk = trig != null && stop != null && trig > stop ? trig - stop : null;
    return {trigger: trig, limit: a.chase_limit, stop,
      sellFrom: risk ? r2(trig + R_SELL_FROM * risk) : null, target: risk ? r2(trig + R_TARGET * risk) : null};
  }

  function planChips(a, pl) {
    const chip = (cls, label, val) => `<div class="pc ${cls}"><span>${label}</span><b class="num">${val}</b></div>`;
    const sell = pl.target == null ? "–" : pl.sellFrom != null ? `${money(pl.sellFrom)}–${money(pl.target)}` : money(pl.target);
    const first = a.role === "held" ? chip("pc-entry", "ENTRY", money(pl.entry))
      : chip("pc-trig", "TRIGGER", money(pl.trigger)) + chip("pc-limit", "BUY LIMIT ≤", money(pl.limit));
    return `${a.role === "held" ? "" : '<div class="ox-h">STOCK <span>call-side levels</span></div>'}<div class="plan">${first}${chip("pc-stop", "STOP LOSS", money(pl.stop))}${chip("pc-sell", "SELL LIMIT", sell)}</div>`;
  }

  function distance(a, pl) {
    if (a.price == null) return "";
    if (a.role === "held") {
      if (pl.stop == null || pl.target == null) return "";
      return `<div class="dist">${pct((a.price - pl.stop) / a.price * 100).replace("+", "")} above stop · ${pct((pl.target - a.price) / a.price * 100).replace("+", "")} to target</div>`;
    }
    if (pl.trigger == null) return "";
    const d = (a.price - pl.trigger) / pl.trigger * 100;
    return `<div class="dist ${d >= 0 ? "over" : ""}">${d >= 0 ? `${d.toFixed(2)}% over the trigger` : `${(-d).toFixed(2)}% under the trigger`}</div>`;
  }

  function card(a, i, left, nowEpoch) {
    const ch = change(a), prev = lastPx[a.symbol], pl = plan(a);
    const flash = prev != null && a.price != null && a.price !== prev ? (a.price > prev ? "flash-up" : "flash-down") : "";
    const age = a.tick_at ? Math.max(0, Math.round(nowEpoch - a.tick_at)) : null;
    const shown = a.put_state === "BUY PUT" ? "BUY PUT" : a.put_state === "BREAKING" && !["BUY", "CHASE"].includes(a.state) ? "BREAKING" : a.state;
    return `<article class="ag s-${esc(shown.replace(/ /g, "_"))} ${flash}" data-sym="${esc(a.symbol)}">
      <div class="ag-h"><span class="ag-sym">${esc(a.symbol)}</span><span class="ag-role">${esc(ROLE[a.role] || "WATCH")}</span>
        <span class="p num">${money(a.price)}</span><span class="c num ${ch > 0 ? "up" : ch < 0 ? "down" : ""}">${pct(ch)}</span>
        <span class="ag-state">${esc(shown)}</span></div>
      <div class="think"><span>${esc(thought(a, left))}</span><span class="age">${age == null ? "no ticks yet" : age < 2 ? "live" : age + "s ago"}</span></div>
      ${countdown(left)}${DeskExtra.chips(a.symbol)}
      <canvas class="cndl" data-i="${i}"></canvas>
      ${planChips(a, pl)}${distance(a, pl)}${DeskExtra.skipButton(a, shown)}${DeskOpts.html(a)}</article>`;
  }
  function countdown(left) {
    if (left == null || !snap || !/ENTRY|OPEN|NO NEW/.test($("phase").textContent)) return "";
    const pctLeft = Math.round((1 - left / BAR_S) * 100);
    return `<div class="cd" title="Signals only count on the 5-minute close"><span>5-min close in <b class="num">${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}</b></span><i class="cd-bar"><i style="width:${pctLeft}%"></i></i></div>`;
  }

  // ---------------------------------------------------------------- candles
  const CANDLE_REFRESH_MS = 30000, BOUNDARY_DELAY_MS = 4000;
  const TF_KEY = "desk.tf";
  let tf = 300, demoCandles = false, lastBucket = null;
  try { tf = localStorage.getItem(TF_KEY) === "900" ? 900 : 300; } catch (e) { /* storage blocked: default 5m */ }
  const LEVELS_REFRESH_MS = 30 * 60 * 1000;
  const candleBy = {};   // symbol -> {bars, at, err, busy}

  async function loadCandles(sym) {
    const c = candleBy[sym] || (candleBy[sym] = {bars: [], at: 0, err: ""});
    if (c.busy) return;
    c.busy = true;
    try {
      const r = await SlowReads.get("/api/candles?symbol=" + encodeURIComponent(sym), SlowReads.FIRST);
      const body = await r.json();
      candleBy[sym] = {bars: body.bars || c.bars, at: Date.now(), err: r.ok ? "" : body.error || "Candles unavailable"};
    } catch (e) {
      candleBy[sym] = {...c, at: Date.now(), err: "Tracker not responding"};
    }
    candleBy[sym].busy = false;
    if (snap && !demo) render(snap);
  }
  const levelsBy = {};   // symbol -> {flip, call_wall, put_wall, at, busy}: estimated once a day on the server
  async function loadLevels(sym) {
    const c = levelsBy[sym];
    if (c && (c.busy || Date.now() - c.at < LEVELS_REFRESH_MS)) return;
    levelsBy[sym] = {...(c || {}), busy: true, at: Date.now()};
    try {
      const L = await (await SlowReads.get("/api/levels?symbol=" + encodeURIComponent(sym), SlowReads.BACKGROUND)).json();
      levelsBy[sym] = {flip: L.flip, call_wall: L.call_wall, put_wall: L.put_wall, at: Date.now(), busy: false};
    } catch (e) {
      levelsBy[sym] = {at: Date.now(), busy: false};   // no levels: the chart just leaves those lines out
    }
  }
  function refreshCandles(agents, epoch) {
    if (demoCandles) return;
    agents.forEach((a) => loadLevels(a.symbol));
    const bucket = Math.floor(epoch / 300);
    const boundary = lastBucket != null && bucket !== lastBucket;
    lastBucket = bucket;
    agents.forEach((a, k) => {
      const c = candleBy[a.symbol];
      if (boundary) setTimeout(() => loadCandles(a.symbol), BOUNDARY_DELAY_MS + k * 150);   // the closed candle, from Yahoo
      else if (!c || (!c.busy && Date.now() - c.at > CANDLE_REFRESH_MS)) loadCandles(a.symbol);
    });
  }

  function chartLines(a, pl) {
    const L = (price, color, label, key, dash) => ({price, color, label, key, dash});
    const O = (price, color, label, dash) => ({price, color, label, key: false, dash, off: true});   // listed when off the chart
    const lv = levelsBy[a.symbol] || {};
    return [
      L(pl.trigger, "--cross", "TRIG", true), L(pl.limit, "--warn", "LIMIT", true, [2, 3]), L(pl.entry, "--hold", "ENTRY", true),
      L(pl.stop, "--sell", "STOP", true), L(pl.target, "--buy", "TARGET", true), L(pl.sellFrom, "--buy", "SELL", true, [2, 3]),
      L(a.put_level, "--put", "PUT TRIG", true),
      L(a.vwap, "--vwap", "VWAP", false, [1, 3]), L(a.pm_high, "--pm", "PM HI", false, [3, 3]),
      O(a.prev_close, "--muted", "PREV", [4, 4]), O(lv.flip, "--warn", "FLIP", [1, 2]),
      O(lv.call_wall, "--buy", "C WALL", [10, 3]), O(lv.put_wall, "--sell", "P WALL", [10, 3]),
    ];
  }
  function drawCharts(box, agents, s) {
    const live = ["live", "demo"].includes((s.stream || {}).state);
    box.querySelectorAll("canvas.cndl").forEach((cv) => {
      const a = agents[+cv.dataset.i], c = candleBy[a.symbol], pl = plan(a);
      const merged = c ? Candles.merge(c.bars, live ? a.ticks : []) : [];
      const lines = chartLines(a, pl);
      cv.setAttribute("role", "img");
      cv.setAttribute("aria-label", `${a.symbol} ${tf / 60}-minute candles${a.price != null ? ", price " + Number(a.price).toFixed(2) : ""}. ` +
        lines.filter((l) => l.price != null && isFinite(l.price)).map((l) => `${l.label} ${Number(l.price).toFixed(2)}`).join(", ") + ".");
      Candles.draw(cv, {bars: Candles.group(merged, tf), sec: tf, live, price: a.price, lines,
        band: pl.sellFrom != null && pl.target != null ? {lo: pl.sellFrom, hi: pl.target, color: "--buy"} : null,
        empty: c && c.err ? c.err : "Loading candles…"});
    });
  }
  function setTf(sec) {
    tf = sec;
    try { localStorage.setItem(TF_KEY, String(sec)); } catch (e) { /* not saved; still switches */ }
    document.querySelectorAll("[data-tf]").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.tf === tf)));
    if (snap) render(snap);
  }
  document.querySelectorAll("[data-tf]").forEach((b) => {
    b.setAttribute("aria-pressed", String(+b.dataset.tf === tf));
    b.addEventListener("click", () => setTf(+b.dataset.tf));
  });
  const outPressed = () => document.querySelectorAll("[data-out]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.out === DeskOpts.daysOut())));
  document.querySelectorAll("[data-out]").forEach((b) => b.addEventListener("click", () => {
    DeskOpts.setDaysOut(b.dataset.out); outPressed();
    if (snap) render(snap);
  }));
  outPressed();

  // ---------------------------------------------------------------- alerts
  function feed(alerts, fresh) {
    if (!alerts.length) { $("feed").innerHTML = `<div class="empty">No alerts yet today.</div>`; return; }
    $("feed").innerHTML = alerts.slice().reverse().map((a) => `<div class="ev k-${esc(a.kind)} ${fresh.has(a.id) ? "fresh" : ""}">
      <span class="w">${esc(a.at)} · ${esc(a.symbol)}</span><span class="t">${esc(a.title)}</span><span class="b">${esc(a.body)}</span></div>`).join("");
  }

  function toast(a) {
    const el = document.createElement("div");
    el.className = "toast"; el.style.setProperty("--c", TOAST_C[a.kind] || "var(--hold)");
    el.innerHTML = `<b></b><span></span>`;
    el.querySelector("b").textContent = a.title; el.querySelector("span").textContent = a.body;
    $("toasts").prepend(el);
    setTimeout(() => el.remove(), TOAST_MS);
  }

  function showTake() {
    const a = queue[0], box = $("take");
    if (!a) { box.hidden = true; return; }
    const big = BIG[a.kind];
    box.style.setProperty("--c", big.c);
    box.innerHTML = `<div class="take-box" role="alertdialog" aria-labelledby="takeK" aria-describedby="takeB">
      <div class="take-k" id="takeK">${big.word}</div><div class="take-s">${esc(a.symbol)}</div>
      <div class="take-t">${esc(a.title)}</div><div class="take-b" id="takeB">${esc(a.body)}</div>
      <div class="take-w">${esc(a.at)} ET${queue.length > 1 ? ` · ${queue.length - 1} more waiting` : ""}</div>
      <button type="button" id="takeOk">Got it</button></div>`;
    box.hidden = false;
    shownAt = Date.now();
    $("takeOk").focus();
  }
  function waiting() {
    const w = document.querySelector("#take .take-w");
    if (w && queue[0]) w.textContent = `${queue[0].at} ET${queue.length > 1 ? ` · ${queue.length - 1} more waiting` : ""}`;
  }
  function dismiss() {
    if (Date.now() - shownAt < DISMISS_GUARD_MS) return;
    queue.shift(); showTake();
  }
  $("take").addEventListener("click", (e) => { if (e.target.id === "takeOk") dismiss(); });
  function keys(key) {
    if (key === "Escape") { const d = document.querySelector("dialog[open]"); if (d) d.close(); else if (!$("take").hidden) dismiss(); }
    else if (key === "1") setTf(900);
    else if (key === "5") setTf(300);
  }
  window.DeskKeys = keys;   // the tracker page forwards 1 / 5 / Esc when the desk tab is showing
  document.addEventListener("keydown", (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey || /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) return;
    if (["Escape", "1", "5"].includes(e.key)) { keys(e.key); e.preventDefault(); }
  });

  function newAlerts(alerts) {
    if (seen === null) { seen = new Set(alerts.map((a) => a.id)); return new Set(); }  // don't replay old alerts on load
    const fresh = new Set();
    alerts.forEach((a) => {
      if (seen.has(a.id)) return;
      seen.add(a.id); fresh.add(a.id);
      if (BIG[a.kind]) {
        if (a.kind === "SELL") { queue.unshift(a); showTake(); }   // a stop can't wait behind a BUY
        else { queue.push(a); if (queue.length === 1) showTake(); else waiting(); }
        if (demo) beep(a.kind);
      }
      else toast(a);
    });
    return fresh;
  }

  // ---------------------------------------------------------------- draw everything
  function render(s) {
    snap = s;
    const left = header(s);
    const fresh = newAlerts(s.alerts || []);
    const rank = (a) => a.put_state === "BUY PUT" ? 0 : a.put_state === "BREAKING" ? Math.min(1, ORDER[a.state] ?? 9) : ORDER[a.state] ?? 9;
    const agents = (s.agents || []).slice().sort((a, b) => rank(a) - rank(b) || a.symbol.localeCompare(b.symbol));
    const box = $("agents");
    if (!agents.length) {
      box.innerHTML = `<div class="banner"><b>No stocks to watch.</b> Add some to your watchlist in the tracker, or press ▶ Demo to see the desk working.</div>`;
    } else {
      const note = (s.stream || {}).state === "closed" || (s.stream || {}).state === "starting"
        ? `<div class="banner">Market closed: these are the last session's candles. Live candles, triggers and alerts start on their own at 9:30 ET (pre-market candles from 4:00). Press <b>▶ Demo</b> to see a made-up session.</div>` : "";
      box.innerHTML = note + agents.map((a, i) => card(a, i, left, s.epoch)).join("");
      refreshCandles(agents, s.epoch);
      if (!demo) DeskExtra.context(agents.map((a) => a.symbol));
      if (!demo) DeskOpts.refresh(agents.filter((a) => a.role !== "held").map((a) => a.symbol), () => { if (snap && !demo) render(snap); });
      drawCharts(box, agents, s);
      if (!demo) DeskExtra.focus(box);
    }
    agents.forEach((a) => { lastPx[a.symbol] = a.price; });
    $("tape").innerHTML = tapeHtml(agents) + tapeHtml(agents);
    feed(s.alerts || [], fresh);
  }
  function tapeHtml(agents) {
    return agents.map((a) => { const c = change(a);
      return `<span><b>${esc(a.symbol)}</b>${money(a.price)} <em class="${c > 0 ? "up" : c < 0 ? "down" : ""}" style="font-style:normal">${pct(c)}</em></span>`; }).join("");
  }

  async function poll() {
    if (demo) return;
    try {
      const r = await fetch("/api/live", {cache: "no-store"});
      render(await r.json());
    } catch (e) {
      $("stream").textContent = "TRACKER NOT RESPONDING"; $("stream").className = "pill bad";
    }
  }

  // ---------------------------------------------------------------- demo: a made-up session, same data shape
  let audio = null;
  function beep(kind) {
    try {
      audio = audio || new AudioContext();
      const buy = kind === "GO" || kind === "PUTGO";
      const notes = buy ? [880, 1175, 880, 1175] : [196, 147, 196, 147];
      notes.forEach((f, k) => {
        const o = audio.createOscillator(), v = audio.createGain(), t = audio.currentTime + k * 0.18;
        o.frequency.value = f; o.type = buy ? "sine" : "square";
        v.gain.setValueAtTime(0.0001, t); v.gain.exponentialRampToValueAtTime(0.25, t + 0.02); v.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
        o.connect(v).connect(audio.destination); o.start(t); o.stop(t + 0.17);
      });
    } catch (e) { /* no audio: the takeover still shows */ }
  }

  /** Made-up 5-minute candles from 4:00 ET up to the demo's start, drifting toward the stock's demo price. */
  function madeUpCandles(x, startEpoch) {
    const out = [], first = Math.floor(startEpoch / 300) * 300 - 300 * 60;
    let p = x.p * (1 - 0.012 + Math.random() * 0.004);
    for (let t = first; t < Math.floor(startEpoch / 300) * 300; t += 300) {
      const left = (Math.floor(startEpoch / 300) * 300 - t) / 300;
      const o = p, drift = (x.p - p) / Math.max(1, left), c = o + drift + (Math.random() - .5) * x.p * 0.003;
      const h = Math.max(o, c) + Math.random() * x.p * 0.0012, l = Math.min(o, c) - Math.random() * x.p * 0.0012;
      const pre = t < startEpoch - (34 * 60 + 35);   // before 9:30 in the demo's 10:04:35 session
      out.push([t, r2(o), r2(h), r2(l), r2(c), pre ? 0 : Math.round(2e5 + Math.random() * 6e5)]);
      p = c;
    }
    return out;
  }

  const NY_TIME = new Intl.DateTimeFormat("en-GB", {timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"});

  function startDemo() {
    const start = Date.now(), base = new Date("2026-11-30T10:04:35-05:00"), ids = {n: 1000};
    const stocks = [
      {symbol: "MU", role: "watch", p: 637.2, prev: 630.25, level: 640.0, plan_stop: 636.2, vwap: 634.1, pm_high: 650.4, path: [[0, 637.2], [8, 640.6], [12, 639.8], [24, 641.9], [40, 643.5], [60, 646.0]]},
      {symbol: "SNDK", role: "held", p: 79.6, prev: 79.9, entry: 80.2, stop: 78.5, target: 84.0, path: [[0, 79.6], [15, 79.1], [30, 78.8], [38, 78.4], [60, 78.1]]},
      {symbol: "GOOGL", role: "watch", p: 278.6, prev: 279.03, level: 280.0, plan_stop: 278.4, vwap: 278.9, pm_high: 282.38, path: [[0, 278.6], [26, 280.3], [33, 279.6], [60, 279.2]]},
      {symbol: "TSLA", role: "watch", p: 388.4, prev: 391.4, level: 392.5, plan_stop: 389.9, put_level: 387.3, vwap: 389.6, pm_high: 391.56, path: [[0, 388.4], [30, 387.6], [36, 386.9], [48, 386.2], [60, 385.4]]},
      {symbol: "META", role: "focus", p: 626.0, prev: 628.56, level: 631.2, plan_stop: 628.1, vwap: 627.3, pm_high: 635.44, path: [[0, 626.0], [60, 627.8]]},
      {symbol: "SPY", role: "watch", p: 726.9, prev: 727.41, level: 728.4, plan_stop: 726.6, vwap: 727.0, pm_high: 731.49, path: [[0, 726.9], [60, 727.6]]},
    ].map((x) => ({...x, ticks: [], state: x.role === "held" ? "HOLDING" : "WATCHING",
      chase_limit: x.level ? Math.round(x.level * 1.01 * 100) / 100 : null}));
    demoCandles = true;
    stocks.forEach((x) => {
      candleBy[x.symbol] = {bars: madeUpCandles(x, base.getTime() / 1000), at: Date.now(), err: ""};
      if (x.level && !x.put_level) x.put_level = r2(x.plan_stop - (x.level - x.plan_stop));
      if (x.role !== "held") DeskOpts.demo(x.symbol, demoOptions(x));
    });
    const alerts = [];
    const fire = (sym, kind, title, body, at) => alerts.push({id: ++ids.n, symbol: sym, kind, title, body, at});
    const along = (path, t) => { const tt = t % 70; let k = path.findIndex((q) => q[0] > tt); if (k < 0) return path[path.length - 1][1];
      if (k === 0) return path[0][1]; const [a0, p0] = path[k - 1], [a1, p1] = path[k]; return p0 + (p1 - p0) * (tt - a0) / (a1 - a0); };
    $("demoTag").hidden = false; $("demoBtn").textContent = "■ Stop demo"; $("demoBtn").classList.add("on");
    seen = null;
    demo = setInterval(() => {
      const t = (Date.now() - start) / 1000, now = new Date(base.getTime() + t * 1000);
      const at = NY_TIME.format(now), epoch = now.getTime() / 1000;
      stocks.forEach((x) => {
        x.p = Math.round((along(x.path, t) + (Math.random() - .5) * x.p * 0.0006) * 100) / 100;
        x.ticks.push([epoch, x.p]); if (x.ticks.length > 120) x.ticks.shift();
        const fired = (k) => alerts.some((a) => a.symbol === x.symbol && a.kind === k);
        if (x.role === "held") {
          if (x.p <= x.stop && !fired("SELL")) { x.state = "SELL"; fire(x.symbol, "SELL", `SELL: ${x.symbol} hit your stop $${x.stop.toFixed(2)}`, `Now $${x.p.toFixed(2)}. Get out; the idea failed. Sell it in Robinhood.`, at); }
          return;
        }
        if (x.put_level && x.put_state !== "BUY PUT") {
          if (x.p < x.put_level && x.put_state !== "BREAKING") { x.put_state = "BREAKING"; fire(x.symbol, "PUTCROSS", `${x.symbol} breaking under $${x.put_level.toFixed(2)}`, `Now $${x.p.toFixed(2)}. Bar closes at :10. Puts only on the close under the low and VWAP.`, at); }
          else if (x.p > x.put_level * 1.0005 && x.put_state === "BREAKING") x.put_state = "WATCHING";
          if (x.symbol === "TSLA" && t >= 50 && x.put_state === "BREAKING") {
            x.put_state = "BUY PUT";
            fire("TSLA", "PUTGO", `BUY PUT signal: TSLA closed $${x.p.toFixed(2)}`, `Under the range low $${x.put_level.toFixed(2)} and VWAP. Put limit and stop are on the Live Desk card. Checklist, then Robinhood.`, at);
          }
        }
        if (x.state === "BUY") return;
        if (x.p > x.level && x.state !== "CROSSING") { x.state = "CROSSING"; fire(x.symbol, "CROSSING", `${x.symbol} crossing $${x.level.toFixed(2)}`, `Now $${x.p.toFixed(2)}. Bar closes at :05. Get ready; buy only on the close.`, at); }
        else if (x.p < x.level * 0.9995 && x.state === "CROSSING") { x.state = "FADED"; fire(x.symbol, "FADED", `${x.symbol} fell back under $${x.level.toFixed(2)}`, `Now $${x.p.toFixed(2)}. Stand down unless it closes back over.`, at); }
        if (x.symbol === "MU" && t >= 25 && x.state === "CROSSING") {
          x.state = "BUY"; x.chase_limit = Math.round(x.p * 1.01 * 100) / 100;
          fire("MU", "GO", `BUY signal: MU closed $${x.p.toFixed(2)}`, `Over $${x.level.toFixed(2)} and VWAP. Limit at or under $${x.chase_limit.toFixed(2)}. Checklist, then Robinhood.`, at);
        }
      });
      render({now: "2026-11-30 " + at, epoch, locked: "", stream: {state: "demo", symbols: stocks.map((x) => x.symbol)}, alerts,
        agents: stocks.map((x) => ({symbol: x.symbol, role: x.role, state: x.state, price: x.p, prev_close: x.prev, tick_at: epoch,
          level: x.level, plan_stop: x.plan_stop, entry: x.entry, vwap: x.vwap, pm_high: x.pm_high, chase_limit: x.chase_limit,
          put_level: x.put_level, put_state: x.put_state || "WATCHING",
          stop: x.stop, target: x.target, ticks: x.ticks.slice()}))});
      if (t > 75) stopDemo();
    }, 1000);
  }
  /** A made-up call and put for a demo stock: near-the-money weeklies priced off the stock (not real quotes). */
  function demoOptions(x) {
    const step = x.p > 500 ? 5 : x.p > 100 ? 2.5 : 1, atm = Math.round(x.p / step) * step;
    const one = (kind, strike, delta) => ({kind, contract: "DEMO", strike, expiry: "2026-12-02", dte: 2, stock_at: x.p,
      limit: r2(x.p * 0.011 + Math.abs(x.p - strike) * 0.1), delta, live_quote: true, trail_pct: 15,
      exits: {take_profit_pct: 30, stop_pct: 15},
      ladder: [30, 55, 80, 105].map((pct) => ({pct}))});
    return {symbol: x.symbol, at: Date.now() / 1000, call: one("call", atm + step, 0.45), put: one("put", atm - step, -0.42)};
  }

  function stopDemo() {
    clearInterval(demo); demo = null; seen = null; queue = []; showTake(); lastPx = {}; DeskOpts.clear();
    demoCandles = false; Object.keys(candleBy).forEach((k) => delete candleBy[k]);
    $("demoTag").hidden = true; $("demoBtn").textContent = "▶ Demo"; $("demoBtn").classList.remove("on");
    poll();
  }
  $("demoBtn").addEventListener("click", () => demo ? stopDemo() : startDemo());
  $("focusBtn").addEventListener("click", () => DeskExtra.toggleFocus());

  window.addEventListener("resize", () => { if (snap) render(snap); });
  DeskExtra.start(() => { if (snap && !demo) render(snap); });
  poll();
  setInterval(poll, POLL_MS);
})();
