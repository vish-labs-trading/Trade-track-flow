// "What's happening": the day's plain-word lines (tracker/commentary.py), latest big, the earlier ones below in a
// fold. Fed by the live connection's "story" topic, or GET /api/commentary while it is down. Information only.
"use strict";
(function () {
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const WHY = {cadence: "5-minute update", phase_change: "Session phase", event: "Something changed"};
  const STATE = {live: "Today, live", after_close: "Today, after the close", pre_open: "Before the open", market_closed: "Market closed"};

  function mount(box) {
    let open = false;
    box.addEventListener("toggle", (e) => { if (e.target.matches("details.st-more")) open = e.target.open; }, true);
    function render(d) {
      if (!d) { box.querySelector(".st-body").innerHTML = `<span class="skel" style="width:60%"></span>`; return; }
      box.querySelector(".st-meta").textContent = d.error ? "" : (STATE[d.state] || "") + " · times ET";
      const body = box.querySelector(".st-body");
      if (d.error && !d.latest) { body.innerHTML = `<p class="meta">${esc(d.error)}</p>`; return; }
      if (!d.latest) { body.innerHTML = `<p class="st-latest st-none">${esc(d.note || "Nothing yet today.")}</p>`; return; }
      const l = d.latest, rest = d.earlier || [];
      const item = (x) => `<li><time>${esc(x.at)}</time><span>${esc(x.text)}</span></li>`;
      body.innerHTML = `<p class="st-latest"><time>${esc(l.at)}</time> ${esc(l.text)}</p>` +
        `<p class="meta st-why">${esc(WHY[l.trigger] || "")}</p>` +
        (rest.length ? `<details class="st-more"${open ? " open" : ""}><summary>Earlier today (${rest.length})</summary><ol class="st-list">${rest.map(item).join("")}</ol></details>` : "");
    }
    render(null);
    return {render};
  }
  window.WsStory = {mount};
})();
