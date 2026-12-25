// "Which reads help": the app's own market reads (index lean, gamma regime, ROOM TIGHT, STRETCHED) scored against
// what SPY and QQQ did next, beside a plain baseline. Data from /api/engine-scores. Information only.
"use strict";
(function () {
  const {esc} = window.WsUtil;
  const VERDICT = {
    collecting: ["Collecting", "info", "Not enough sessions or reads yet to say."],
    helps: ["Helps", "good", "Its 95% range sits wholly above the baseline's."],
    no_better: ["No better", "warn", "Its 95% range overlaps the baseline's: no proven edge."],
    worse: ["Worse", "bad", "Its 95% range sits wholly below the baseline's."],
    no_baseline: ["No baseline", "info", "Nothing plain to compare it with yet."],
  };

  function rate(t) {
    if (!t || t.rate == null) return `<span class="eg-na">–</span>`;
    return `<b>${t.rate.toFixed(1)}%</b><small>${t.right}/${t.scored} · 95% ${t.range[0]}–${t.range[1]}%</small>`;
  }
  function row(e, need) {
    const [word, tone, why] = VERDICT[e.verdict] || [e.verdict, "info", ""];
    const base = e.baseline && e.baseline.main;
    const days = e.days ? `${e.days.ahead} ahead · ${e.days.behind} behind · ${e.days.tied} even` + (e.days.no_read ? `<small>${e.days.no_read} with no read</small>` : "") : "–";
    const flat = e.main ? `${e.main.flat} flat · ${e.main.no_read} no read` : "";
    const sixty = e.m60 ? `<small>+60 min: ${e.m60.rate == null ? "–" : e.m60.rate.toFixed(1) + "%"}</small>` : "";
    const have = e.inputs_available ? `<small>Sessions with data: ${Object.keys(e.inputs_available).map((k) => esc(k) + " " + e.inputs_available[k]).join(" · ")}</small>` : "";
    return `<tr><th scope="row">${esc(e.label)}<small>${e.sessions} session${e.sessions === 1 ? "" : "s"} · ${esc(e.main_label)} · ${flat}</small>${have}</th>` +
      `<td class="eg-r">${rate(e.main)}${sixty}</td>` +
      `<td class="eg-r">${base ? rate(base) : `<span class="eg-na">–</span>`}<small>${esc(e.baseline_label || "none")}</small></td>` +
      `<td>${days}</td>` +
      `<td><span class="pill ${tone}" title="${esc(why)}">${word}</span>` +
      (e.verdict === "collecting" ? `<small>${Math.min(e.sessions, need.s)}/${need.s} sessions · ${Math.min(e.main.scored, need.r)}/${need.r} reads</small>` : "") + `</td></tr>`;
  }
  const LV_VERDICT = {collecting: "Collecting", v2_better: "v2 better on 2+ tests", v1_better: "v1 better on 2+ tests", no_clear_winner: "No clear winner"};
  const num = (x, f) => x == null ? `<span class="eg-na">–</span>` : f(x);
  const pc = (x) => Math.round(x * 100) + "%";
  function levelsHtml(l) {
    if (!l) return "";
    const cell = (v, k) => {
      const s = l[v], win = l.verdict !== "collecting" && l.wins[k] === v ? " ✓" : "";
      if (k === "range") return `<td>${num(s.range_ratio, (x) => "<b>" + x.toFixed(2) + "</b>")}${win}<small>${s.range_slots} hour slots</small></td>`;
      if (k === "walls") return `<td>${num(s.wall_edge, (x) => "<b>" + (x >= 0 ? "+" : "") + pc(x) + "</b>")}${win}<small>walls ${num(s.wall_stall, pc)} of ${s.wall_touches} · mirror ${num(s.control_stall, pc)} of ${s.control_touches}</small></td>`;
      return `<td>${num(s.pain_rate, (x) => "<b>" + pc(x) + "</b>")}${win}<small>${s.pain_right} right · ${s.pain_wrong} wrong</small></td>`;
    };
    const rows = [["range", "Next-hour range, positive ÷ negative gamma (lower is better)"],
      ["walls", "Stalls at walls minus at the mirrored level (higher is better)"],
      ["pain", "Close nearer max pain than the open"]];
    return `<h3 class="eg-h">Key levels: current (v1) vs candidate (v2)</h3>` +
      `<p class="meta">${esc(LV_VERDICT[l.verdict] || l.verdict)} · ${Math.min(l.sessions, l.min_sessions)}/${l.min_sessions} sessions${l.funds.length ? " · " + l.funds.map(esc).join(", ") : ""}. ` +
      `Both are scored from the levels worked out before the open, on the same days. v2 uses every expiration within 45 days and leaves out contracts with an implied volatility under 3% or over 300%. The card keeps using v1 unless you switch.</p>` +
      `<div class="eg-wrap"><table class="eg"><thead><tr><th scope="col">Test</th><th scope="col">v1</th><th scope="col">v2</th></tr></thead><tbody>` +
      rows.map(([k, label]) => `<tr><th scope="row">${label}</th>${cell("v1", k)}${cell("v2", k)}</tr>`).join("") + `</tbody></table></div>`;
  }

  function render(box, d) {
    if (!d) { box.innerHTML = `<section class="card"><h2>Which reads help</h2><span class="skel" style="width:50%"></span></section>`; return; }
    if (d.error) { box.innerHTML = `<section class="card err"><h2>Which reads help</h2>${esc(d.error)} <button class="btn" type="button" data-egretry>Retry</button></section>`; return; }
    const need = {s: d.min_sessions, r: d.min_reads};
    const span = d.first_day ? `${esc(d.first_day)} to ${esc(d.last_day)}` : "no sessions yet";
    box.innerHTML = `<section class="card"><div class="chead"><h2>Which reads help</h2><span class="spacer"></span>` +
      `<span class="meta">${span}</span></div>` +
      `<p class="meta">${esc(d.basis)} A verdict waits for ${need.s} sessions and ${need.r} scored reads. Information only: no score changes a signal.</p>` +
      `<div class="eg-wrap"><table class="eg"><thead><tr><th scope="col">Read</th><th scope="col">Right</th><th scope="col">Baseline</th>` +
      `<th scope="col">Days vs baseline</th><th scope="col">Verdict</th></tr></thead><tbody>${d.engines.map((e) => row(e, need)).join("")}</tbody></table></div>` +
      `<p class="meta">Index lean: SPY and QQQ's average move 30 minutes after each half-hour read; the baseline is scored on the same slots, and a day counts ahead when the lean got more of them right. Gamma regime: positive says a smaller day than the last 5, negative a bigger one. ROOM TIGHT and STRETCHED are recorded when an options card shows the tag, scored 60 minutes later.</p>${levelsHtml(d.levels)}</section>`;
  }

  function mount(box) {
    let token = 0;
    async function load() {
      const my = ++token;
      render(box, null);
      let d;
      try {
        const r = await fetch("/api/engine-scores", {cache: "no-store"});
        const j = await r.json();
        d = r.ok ? j : {error: j.error || "Scores unavailable."};
      } catch (e) { d = {error: "Tracker not responding."}; }
      if (my === token) render(box, d);
    }
    box.addEventListener("click", (e) => { if (e.target.closest("[data-egretry]")) load(); });
    load();
    return {load};
  }

  const st = document.createElement("style");
  st.textContent = `
.eg-wrap{overflow-x:auto}.eg{width:100%;border-collapse:collapse;font-size:13.5px}
.eg th,.eg td{text-align:left;padding:10px 10px 10px 0;border-bottom:1px solid var(--line);vertical-align:top}
.eg thead th{font-size:12px;color:var(--muted);font-weight:600}
.eg small{display:block;color:var(--muted);font-size:12px;font-weight:400;margin-top:2px}
.eg-h{font-size:15px;margin:20px 0 4px}.eg-r b{font-size:15px}.eg-na{color:var(--muted)}
@media (max-width:760px){.eg thead{display:none}.eg tr{display:grid;grid-template-columns:1fr 1fr;gap:4px 12px;padding:10px 0;border-bottom:1px solid var(--line)}
.eg th[scope=row]{grid-column:1/-1}.eg th,.eg td{border:0;padding:0}}`;
  document.head.appendChild(st);
  window.WsEngines = {mount};
})();
