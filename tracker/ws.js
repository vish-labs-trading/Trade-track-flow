// Workspace desk: the top bar (market status, ET clock, colours), the collapsible sidebar, the guardrails strip, the
// session window line, the regime row, and the polling that feeds the chart, cards and rails. Information only.
"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const money = (v) => v == null ? "–" : (v < 0 ? "−$" : "$") + Math.abs(v).toFixed(0);
  const signed = (v, d = 2) => v == null ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(d);
  const THEMES = ["auto", "light", "dark"];
  const POLL = {today: 60000, live: 5000, held: 15000, lean: 60000, ctx: 60000, story: 60000};
  const store = {
    get(k, d) { try { const v = localStorage.getItem("tt-" + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("tt-" + k, JSON.stringify(v)); } catch (e) { /* private window: fine */ } },
  };
  const state = {today: null, live: {agents: []}, held: [], lean: null, ctx: null, closes: null};
  const getJSON = (url) => fetch(url, {cache: "no-store"}).then((r) => r.json());
  const visible = () => document.visibilityState === "visible";

  // ---------------------------------------------------------------- top bar
  function applyTheme(t) { if (t === "auto") document.documentElement.removeAttribute("data-theme"); else document.documentElement.setAttribute("data-theme", t); }
  function drawTheme() {
    const t = store.get("theme", "auto");
    $("themeBtn").textContent = {auto: "◐", light: "☀", dark: "☾"}[t];
    $("themeBtn").setAttribute("aria-label", "Colours: " + t + " (click to change)");
  }
  $("themeBtn").addEventListener("click", () => {
    const t = THEMES[(THEMES.indexOf(store.get("theme", "auto")) + 1) % THEMES.length];
    store.set("theme", t); applyTheme(t); drawTheme();
  });
  applyTheme(store.get("theme", "auto")); drawTheme();
  function setCollapsed(on) {
    document.body.classList.toggle("collapsed", on);
    $("collapseBtn").setAttribute("aria-expanded", String(!on));
    $("collapseBtn").innerHTML = on ? "⇥" : "⇤ <span>Collapse</span>";
  }
  $("collapseBtn").addEventListener("click", () => { const on = !document.body.classList.contains("collapsed"); store.set("sideCollapsed", on); setCollapsed(on); });
  setCollapsed(store.get("sideCollapsed", false));
  const clockFmt = new Intl.DateTimeFormat("en-US", {timeZone: "America/New_York", weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit"});
  const localFmt = new Intl.DateTimeFormat("en-US", {hour: "numeric", minute: "2-digit", timeZoneName: "short"});
  const sameZone = () => new Date().toLocaleString("en-US", {timeZone: "America/New_York"}) === new Date().toLocaleString("en-US");
  function tick() {
    const local = WsUtil.display().localTime && !sameZone() ? " · " + localFmt.format(new Date()) + " your time" : "";
    $("clock").textContent = " · " + clockFmt.format(new Date()) + " ET" + local;
  }
  const OPEN_STATES = ["no-trade", "open", "closing"];
  function drawMarket() {
    const w = state.today && state.today.window;
    const open = OPEN_STATES.includes(w);
    $("mkt").querySelector(".dot").className = "dot " + (open ? "open" : "closed");
    $("mktText").textContent = w ? (open ? "Market open" : "Market closed") : "…";
  }

  // ---------------------------------------------------------------- guardrails + session window
  function drawRails() {
    const t = state.today, box = $("rails");
    if (!t || t.error) { box.innerHTML = `<span class="err">${esc((t && t.error) || "Today's numbers aren't available.")}</span>`; return; }
    const lock = t.lock || {}, loss = Math.round(t.loss || 0);
    box.classList.toggle("locked", !!lock.locked);
    box.innerHTML = `<span class="gr"><b>Trades</b> ${t.trades} / ${t.max_trades}</span>` +
      `<span class="gr"><b>Day P&amp;L</b> <span class="${t.pnl < 0 ? "down" : t.pnl > 0 ? "up" : ""}">${money(t.pnl)}</span> · lock at −$${t.max_loss}</span>` +
      `<span class="gr"><b>Losses</b> ${lock.losses || 0} / ${lock.after || 2}</span>` +
      `<span class="gr"><b>Max</b> ${money(t.max_option_order)} a trade · ${money(t.max_option_loss)} loss</span>` +
      `<span class="spacer"></span><span class="pill ${lock.locked ? "bad" : "good"}">● ${lock.locked ? "LOCKED · " + esc(lock.why) : "OK"}</span>`;
    const win = $("window");
    win.classList.toggle("locked", !!lock.locked);
    const ev = (t.events_today || []).map((e) => e.label).join(" · ");
    const nx = (t.next_24h || [])[0];
    const inTime = (m) => m >= 60 ? Math.floor(m / 60) + "h " + (m % 60) + "m" : m + "m";
    const next = nx ? `Next 24 hours: ${nx.label} · ${nx.impact === "market" ? "market hours" : nx.impact + " impact"} · in ${inTime(nx.in_min)}` : "Next 24 hours: no scheduled releases";
    win.textContent = (lock.locked ? "Locked for today: no new trades. " : "") + (t.window_line || "") + (ev ? " · " + ev : "") + " · " + next;
  }

  // ---------------------------------------------------------------- regime row
  function drawRegime() {
    const c = state.ctx, lean = state.lean, out = [];
    const g = c && c.gamma;
    out.push(g ? `<span class="pill ${g.regime === "positive" ? "good" : "warn"}" title="Estimated from open interest. Above the flip dealer hedging tends to damp moves; below it, moves tend to run.">● ${g.regime === "positive" ? "Positive" : "Negative"} gamma · SPY ${signed(g.to_flip_pct)}% to flip${g.state === "stale" ? " · last session" : ""}</span>`
      : `<span class="pill">Gamma unavailable</span>`);
    const now = lean && lean.now;
    out.push(lean && !lean.error ? `<span class="pill ${now && now.lean === "calls" ? "good" : now && now.lean === "puts" ? "bad" : ""}" title="${esc(now ? now.rule : "")}">Lean: ${now ? esc(now.lean[0].toUpperCase() + now.lean.slice(1)) + (now.weight === "half" ? " (half)" : "") + (now.posture === "sit_aside" ? " · sit aside" : "") + " since " + esc(now.time) + (lean.live && lean.points && lean.points.length && lean.points[lean.points.length - 1].m - now.m < 45 ? " · New" : "") : "none yet"}${lean.live ? "" : " · last session"}</span>`
      : `<span class="pill">Lean unavailable</span>`);
    const tp = lean && !lean.error && lean.live ? lean.tape : null;
    const vx = c && c.vix ? Number(c.vix.value) : null;
    const pause = tp && tp.state === "macro_window" ? "Macro window" : tp && tp.state === "chop" ? "Chop" : vx != null && vx >= 25 ? "Extreme vol" : "";
    if (tp) out.push(`<span class="pill ${tp.state === "normal" ? "" : "warn"}" title="${esc(tp.why || "The lean flipped " + tp.flips_30m + " times in 30 minutes, " + tp.flips_session + " today. Chop is 2 in 30 minutes or 3 in a session.")}">Tape: ${tp.state === "chop" ? "Chop" : tp.state === "macro_window" ? "Macro window" : "Normal"}${pause ? " · Prime paused" : ""}</span>`);
    const d = c && c.stocks && c.stocks.SPY && c.stocks.SPY.day_type;
    out.push(d ? `<span class="pill ${d.type === "trend" ? "good" : d.type === "chop" ? "warn" : ""}" title="First hour's range ${d.range_x}× the last ${d.days} days' · crossed VWAP ${d.crosses} times">${d.type === "trend" ? "Trend day" : d.type === "chop" ? "Chop day · size down" : "Normal day"}</span>`
      : `<span class="pill" title="Needs the first hour of today's session">Trend / chop: after the first hour</span>`);
    const v = c && c.vix;
    out.push(v ? `<span class="pill ${v.tier === "elevated" || v.tier === "volatile" || v.mood === "nervous" || v.mood === "fear" ? "warn" : ""}" title="Under 13 quiet · 13-20 normal · 20-25 elevated · 25+ volatile (Prime pauses at 25+)">VIX ${Number(v.value).toFixed(2)} · ${esc(v.tier || v.mood)}</span>` : `<span class="pill">VIX unavailable</span>`);
    $("regime").innerHTML = out.join("");
    drawV2(lean);
    $("regAsOf").textContent = state.ctxAt ? "checked " + new Date(state.ctxAt).toLocaleTimeString("en-US", {timeZone: "America/New_York", hour: "numeric", minute: "2-digit"}) + " ET" : "";
  }

  // Lean v2 (scored on its own; the lean above is unchanged): one small line, only when the tracker sends it.
  const VERDICT = {collecting: "collecting", helps: "helps", no_better: "no better than the baseline", worse: "worse than the baseline", no_baseline: "no baseline yet"};
  function drawV2(lean) {
    const v2 = lean && !lean.error ? lean.v2 : null, n = v2 && v2.now, box = $("leanV2");
    if (!n) { box.textContent = ""; box.removeAttribute("title"); return; }
    const verdict = v2.verdict ? VERDICT[v2.verdict] || v2.verdict : "scoring…";
    box.textContent = "Lean v2: " + n.word + " · scorecard: " + verdict;
    const ins = v2.inputs || {};
    box.title = Object.keys(ins).map((k) => k + ": " + ins[k].reason).join("\n");
  }

  // ---------------------------------------------------------------- feeds
  const chart = OrbChart.mount($("orb"));
  if (window.KeyLevels) KeyLevels.mount($("levelsCard"));
  // Outside market hours the live feed has no prices: show the last session's close instead (asked again only when
  // the board changes, or every 10 minutes; never on the 5-second loop).
  const CLOSES_MS = 600000;
  let closesFor = "", closesAt = 0;
  const shut = () => !!(state.today && state.today.window && !OPEN_STATES.includes(state.today.window));
  async function loadCloses() {
    const syms = (state.live.agents || []).map((a) => a.symbol).filter(Boolean).slice(0, 12).join(",");
    if (!shut() || !syms || (syms === closesFor && Date.now() - closesAt < CLOSES_MS)) return;
    closesFor = syms; closesAt = Date.now();
    try {
      const d = await getJSON("/api/last-close?symbols=" + encodeURIComponent(syms));
      state.closes = d && d.closes ? d.closes : null;
    } catch (e) { closesAt = 0; }   // try again on the next update
    drawCards();
  }
  function drawCards() {
    const closes = shut() ? state.closes : null;
    WsCards.renderSignals($("signals"), $("sigMeta"), state.live, state.today, drawCards, closes);
    WsCards.renderWatchlist($("watchlist"), $("wlMeta"), state.live, (sym) => {
      chart.show(sym);
      $("orb").scrollIntoView({behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
    }, closes);
    $("heldCard").hidden = !state.held.length;
    $("held").innerHTML = state.held.map(WsCards.heldCard).join("");
  }
  // Each feed has one "apply" step, used by both the live connection and the timers.
  const apply = {
    today(d) { state.today = d; drawMarket(); drawRails(); drawCards(); loadCloses(); },
    live(d) { state.live = d; chart.setBoard((state.live.agents || []).map((a) => a.symbol)); drawCards(); loadCloses(); },
    held(d) { if (d) state.held = d.held || []; drawCards(); },
    lean(d) { state.lean = d; chart.setLean(state.lean); drawRegime(); },
    ctx(d) { state.ctx = d; if (d) state.ctxAt = Date.now(); drawRegime(); },
  };
  // "What's happening" only when its script loaded (a tracker started before it existed has no story feed, and
  // asking its live connection for one would refuse the whole connection).
  const story = window.WsStory ? WsStory.mount($("storyCard")) : null;
  if (story) { $("storyCard").hidden = false; apply.story = (d) => story.render(d); }
  async function loadStory() { if (!story) return; let d; try { d = await getJSON("/api/commentary"); } catch (e) { d = {error: "Tracker not responding."}; } apply.story(d); }
  async function loadToday() { let d; try { d = await getJSON("/api/today"); } catch (e) { d = {error: "Tracker not responding."}; } apply.today(d); }
  async function loadLive() { let d; try { d = await getJSON("/api/live"); } catch (e) { d = {error: "Tracker not responding.", agents: state.live.agents || []}; } apply.live(d); }
  async function loadHeld() { let d = null; try { d = await getJSON("/api/held-options"); } catch (e) { /* keep the last cards */ } apply.held(d); }
  async function loadLean() { let d; try { d = await getJSON("/api/lean"); } catch (e) { d = {error: "Tracker not responding."}; } apply.lean(d); }
  async function loadCtx() { let d = null; try { d = await getJSON("/api/desk-context?symbols=SPY"); } catch (e) { /* shown as unknown */ } apply.ctx(d); }
  // ---------------------------------------------------------------- views: Desk / Results / Session recap
  const drawer = WsDrawer.create();
  const open = (id, from, filters) => drawer.open(id, from, filters);
  const views = {results: WsResults.mount($("view-results"), open), recap: WsRecap.mount($("view-recap"), open), brief: WsBrief.mount($("view-brief")), journal: WsJournal.mount($("view-journal"), open)};
  const NAMES = {desk: "Desk", results: "Results", journal: "Journal", recap: "Session recap", brief: "Morning brief"};
  const loaded = {};
  function route() {
    const name = Object.keys(NAMES).includes(location.hash.slice(1)) ? location.hash.slice(1) : "desk";
    Object.keys(NAMES).forEach((v) => { $("view-" + v).hidden = v !== name; });
    document.querySelectorAll("[data-nav]").forEach((a) => a.dataset.nav === name ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
    document.body.classList.toggle("wide", name !== "desk");
    document.title = "Trader Tracker · " + NAMES[name];
    drawer.close();
    if (views[name] && (!loaded[name] || name === "brief")) { loaded[name] = true; views[name].load(); }   // the brief is re-read each visit
  }
  const adder = WsAdd.mount({onSaved() {   // a new trade: refresh what's showing, re-read the rest on next visit
    Object.keys(loaded).forEach((k) => { if (k !== location.hash.slice(1)) delete loaded[k]; });
    const cur = location.hash.slice(1);
    if (views[cur]) (views[cur].refresh || views[cur].load)();
  }});
  document.addEventListener("click", (e) => { const b = e.target.closest("[data-addtrade]"); if (b) adder.open(b); });
  window.addEventListener("hashchange", route);
  route();

  // ---------------------------------------------------------------- command palette
  const go = (href) => () => { location.href = href; };
  const PLACES = [["Desk", "#desk", "this page"], ["Results", "#results", "hit rates and trades"], ["Journal", "#journal", "every trade, newest first"], ["Session recap", "#recap", "the day after 4:05 PM"], ["Morning brief", "#brief", "before the open"],
    ["Tracker (old)", "/#tracker", "old screens"], ["Options flow", "/#flow", "old screens"], ["News", "/news", "headlines"], ["Health", "/health", "data feeds"]];
  const palette = WsPalette.mount({
    places: () => PLACES.map(([label, href, hint]) => ({label, hint, go: go(href)}))
      .concat([{label: "Add a trade", hint: "one by hand or a CSV", go: () => adder.open($("palBtn"))}]),
    tickers: () => ["SPY", "QQQ", "IWM"].concat((state.live.agents || []).map((a) => a.symbol)),
    openTicker(sym) {
      if (location.hash.slice(1) !== "desk" && location.hash) location.hash = "#desk";
      chart.show(sym);
      const box = $("orb");
      box.scrollIntoView({behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
      box.querySelector("svg").focus({preventScroll: true});
    },
  });
  $("palBtn").addEventListener("click", () => palette.open());
  WsAlerts.mount($("alertsBtn"));
  WsPacks.mount($("wlPacks"), () => ((state.live && state.live.agents) || []).map((a) => a.symbol));

  WsCards.wireActions(document.body, () => state, () => { loadHeld(); loadLive(); loadToday(); });
  tick(); setInterval(tick, 1000);
  loadToday(); loadLive(); loadHeld(); loadLean(); loadCtx(); loadStory();
  // Live connection first; the timers below only run while it is down.
  let streamState = "connecting";
  const liveNote = document.createElement("span");
  liveNote.className = "live-note";
  liveNote.setAttribute("aria-live", "polite");
  $("mkt").appendChild(liveNote);
  const NOTES = {reconnecting: "Lost the live connection; trying again.", polling: "Lost the live connection; checking on a timer until it's back."};
  const line = WsUtil.stream("/api/stream", Object.keys(apply), (topic, data) => apply[topic](data), (st) => {
    streamState = st;
    liveNote.textContent = NOTES[st] ? " · reconnecting…" : "";
    liveNote.title = NOTES[st] || "";
  });
  const polling = () => visible() && streamState !== "live";
  const follow = () => { if (visible()) line.start(); else line.stop(); };
  document.addEventListener("visibilitychange", follow);
  window.addEventListener("pagehide", () => line.stop());
  window.addEventListener("pageshow", follow);
  follow();
  setInterval(() => polling() && loadToday(), POLL.today);
  setInterval(() => polling() && loadLive(), POLL.live);
  setInterval(() => polling() && loadHeld(), POLL.held);
  setInterval(() => polling() && loadLean(), POLL.lean);
  setInterval(() => polling() && loadCtx(), POLL.ctx);
  setInterval(() => polling() && loadStory(), POLL.story);
})();
