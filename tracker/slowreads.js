// The Live Desk's slow reads (candles, option cards, context, levels) take turns, because a browser opens only 6
// connections to the tracker and these can fill them all: then even your own limits, plan and journal have to wait.
// At most MAX run at once, which leaves connections free for everything else. Information only: no orders.
"use strict";
(function () {
  const MAX = 4, STEP_MS = 15000;
  const FIRST = 0, NORMAL = 1;
  const BACKGROUND = 2;   // also one at a time: the once-a-day levels, then the context that reuses them
  const line = [];
  let running = 0, background = 0;

  /** Start what may run now. Waiting too long moves a read up, so nothing waits forever behind newer ones. */
  function next() {
    while (running < MAX) {
      const ready = line.filter((x) => x.rank !== BACKGROUND || !background);
      if (!ready.length) return;
      const x = ready.reduce((a, b) => (b.due < a.due ? b : a));
      line.splice(line.indexOf(x), 1);
      start(x);
    }
  }
  function start(x) {
    const mine = x.rank === BACKGROUND ? 1 : 0;
    running += 1; background += mine;
    const done = () => { running -= 1; background -= mine; next(); };
    fetch(x.url, {cache: "no-store"}).then((r) => { done(); x.resolve(r); }, (e) => { done(); x.reject(e); });
  }
  /** Like fetch(url, {cache: "no-store"}), but in turn. */
  function get(url, rank) {
    return new Promise((resolve, reject) => {
      line.push({url, rank, due: Date.now() + rank * STEP_MS, resolve, reject});
      Promise.resolve().then(next);   // after everything asked for in this same step, so the order is by rank
    });
  }
  window.SlowReads = {get, FIRST, NORMAL, BACKGROUND};
})();
