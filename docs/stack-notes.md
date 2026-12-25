# Stack notes

A short map for anyone adding a feature. Information only: nothing in this app places orders.

## Stack
- **Python 3.9+, standard library first.** `track.py` is the CLI; `track.py app` serves the local web app
  (`tracker/server.py`, `http.server`, port 8765). Tests: `python3 -m unittest discover -s tests` (CI runs the same).
- **Front end:** plain HTML + JS, no build step. `tracker/app.html` (Tracker tab, light and dark), `tracker/desk.html`
  (Live Desk, dark only), and one script per feature in `tracker/*.js`. Every script must be listed in
  `server.STATIC`, and the page CSP only runs scripts that carry the page's nonce.
- **Personal data** lives in `trader/` (git-ignored): settings (`tracker.json`, `config.json`), journal, caches.

## Data
- **Bars:** `tracker/bars.py`: Yahoo first, with an optional bring-your-own-key backup feed. Delayed or free data:
  fine for review, not for live triggers.
- **Live ticks:** `tracker/livestream.py` (Yahoo push stream). Its `Watcher` also runs the 9:00 weekday jobs
  (pre-market summary, self-test, backup, key levels).
- **Option chains:** `tracker/optchain.py` (Yahoo, delayed, cached 60 s). Open interest updates overnight.

## Where things are
| Area | Files |
|---|---|
| ORB signals (opening range, VWAP, 5-min close trigger, chase limit) | `signals.py`, `livealert.py` |
| Sell ladder, stop, trail, daily locks | `habits.py`, `ticket.py`, `options.py` |
| Dealer gamma: walls, flip, max pain, corridor | `gex.py` |
| Key levels card (SPY / QQQ / IWM) | `keylevels.py`, `levels.js`, `/api/levels` |
| Expected move (ATM straddle), IV rank | `indicators.py` |
| Source, as-of time and fresh / stale / unavailable | `freshness.py` |
| Live Desk candles and price lines | `candles.js`, `desk.js` |
| Which reads help: lean, gamma regime and tags scored vs a baseline | `enginescore.py`, `wsengines.js`, `/api/engine-scores` |
| Lean v2: the lean lowered (never flipped) by flow, gamma, VIX, sectors, macro windows and traps | `leanv2.py`, `enginescore.lean_v2_day`, `/api/lean` `v2`, `ws.js` drawV2 |
| What's happening: plain-word lines from stored facts (no AI), fact hash, per-day timeline | `commentary.py`, `wsstory.js`, `/api/commentary`, hub topic `story` |
| Options flow audit (coverage, gaps, how sides were decided) | `flowaudit.py`, `flow.py` |
| Shadow plays (filter cost, random baseline) | `shadows.py`, `playscan.py`, `playedge.costs` |
| Keep the Mac awake in market hours | `awake.py` |
| Chart confirmation wait list | `chartwait.py`, `playscan.confirm_waiting` |
| Desk alerts (settings, lead time, throttle) | `deskalerts.py`, `server.desk_alerts_loop`, `wsalerts.js` |
| Tape state, Prime pauses, lean cooldown | `tape.py` |
| Flow basis labels, coverage sentence, names table | `flownames.py`, `flow.js` |
| Live connection (SSE hub) | `hub.py`, `server.py` `_stream`/`start_hub`, `wsutil.js` `stream` |
| IV by expiration | `ivterm.py`, `options.js` ivTerm |
| Calendar block, Sources & freshness | `calview.py`, `sources.py`, `server.sources_page`, `wscal.js` |
| Key levels v1 vs v2 scoring | `keylevels.build_v2`, `levelscore.py` |
| Plays finder and outcome math | `playscan.py`, `playreads.py`, `plays.py` |
| Journal and results | `journal.py`, `insights.py`, `results.js` |
| Review after each trade (followed plan, went right, would change), Reviews by week | `tradereview.py`, `held.sell`, `wscards.js`, `wsresults.js` |
| Last close on the Desk outside market hours | `liveapi.last_close_page`, `/api/last-close`, `ws.js` loadCloses |

## Rules for new modules
- Missing data is never 0: return `None` and show "unavailable". Attach a `freshness` stamp to market numbers.
- All times are New York time (`clock.now_ny()`); early-close days come from `events.py`.
- Outbound calls only via the host allow-list in `safeurl.py`.
