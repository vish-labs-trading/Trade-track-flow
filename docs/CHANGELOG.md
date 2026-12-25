# Changelog

## Unreleased

### Plays tab opens about 10 times faster
- The Plays page worked every play's score out from scratch about 13 times on each load, and again every 15
  seconds. Scores are now remembered between loads (`tracker/playscores.py`) and only plays with a new price are
  scored again. The numbers on the page are the same.
- A remembered score is used only when the play's entry, alert time, every price in its record, the stop, the
  milestones and the market calendar are all unchanged. The first load after the app starts takes about half as
  long as before.
- `trader/plays.json` is saved on one line: about a third of the size, and quicker to write every minute. Older
  files still load.

### Run it on a home server, only when you want
- `track.py remote start | stop | status | open | move` (or the short `bin/tracker start`, once linked into your
  PATH). Start updates the server to the published main, starts the app there and opens a private SSH tunnel on
  the same port, so the page address and its safety checks don't change; stop shuts it down and copies the
  server's data back to this Mac as a backup. Move is the one-time copy of `trader/` to the server, checked file
  by file; until it has run, stop never copies anything back.
- Settings go in `remote.json` (git-ignored): the server's addresses, tried in order, the folder and the port.
- Works on Linux servers: banners and the voice need a Mac, so on a server they quietly do nothing for now.

### Lean stops at the real close
- On a 1:00 PM early close, the lean (and Lean v2 and the scorecard) no longer counts the 1:00–1:05 PM bar as
  part of the session; before, it only cut bars at 4:00 PM. Saved scorecard days on half days are rebuilt once
  from the cached bars (kept as they were if the bars are gone).
- The calendar now knows Thanksgiving 2026 (Nov 26, closed) and the 1:00 PM close the day after (Nov 27), so
  replays of those days are right too.

### What's happening, in plain words
- A new Desk card, "What's happening", says what changed today in short sentences, e.g. "SPY lost the flip
  (723.78) at 10:42 AM: dealers now push moves further." The latest line is big; the rest of today's lines sit
  below in a fold. Before 9:00 AM it says "Nothing yet today."; after the close it keeps the day's lines.
- Lines come from fixed sentences filled with facts the app already has: lean changes (and lean v2 when it reads
  differently), SPY crossing the gamma flip, a touch of the call or put wall, VIX up 10% or more, a Fed / CPI /
  jobs window opening and closing, the biggest 5-minute window of SPY and QQQ option flow, tech or defensives
  taking the lead, and the session's phases (open, range set at 10:00, lunch at 12:00, power hour at 3:00, the
  close, 1:00 PM on an early close). No AI and nothing sent anywhere.
- Checked every 5 minutes. A line is added only when the facts change (a hash of the fact ids); a "where things
  stand" line comes when SPY moves another half percent from the open and no other line came in the last 15
  minutes. Each line keeps the facts it came from, saved per day in trader/state/story/ (the last 60 lines, 10
  days kept).
- Rides the Desk's live connection (topic "story", once a minute) and falls back to /api/commentary.
  A tracker started before this update needs a restart to show the card.

### Lean v2, scored beside the lean
- A second lean, "Lean v2", starts from the same SPY / QQQ rules (R1–R6) and then checks six things the app
  already has: option flow on SPY and QQQ over the last 30 minutes, SPY against the gamma flip worked out before
  the open, VIX up 10% or more today (risk-off), tech (XLK) against defensives (XLP, XLV), the minutes around a
  Fed, CPI or jobs release (5 before to 15 after; Fed until 2:45 PM), and a bull or bear trap (a new day high
  that closes back under the opening-range high within two bars, or the mirror for lows).
- A check that points against the lean lowers it one step (full → half → neither); a release window says sit
  aside. The checks never turn calls into puts or back and never raise a lean. Each read names the checks that
  lowered it, e.g. "Calls (half) · VIX risk-off lowered it".
- It does not replace the lean anywhere. The Desk shows it as one small line under Market regime with its
  scorecard verdict; hover it for each check's reason. Results scores it as its own engine on the same slots and
  baseline, and says how many sessions had data for each check (flow files and before-the-open gamma levels only
  go back a few days; a check without data counts as no change). Saved lean scores are kept as they are; v2 is
  added beside them.

### Journal: Download CSV
- A "Download CSV" button on the Journal saves the trades shown, with your search, kind filter and sort, as a
  spreadsheet file (journal-YYYY-MM-DD.csv): date, time, symbol, contract, side, qty, entry, exit, P&L, % move,
  source, grade, followed plan, what went right, what you'd change, note. Numbers are plain (no $ signs); empty
  cells mean not known or still open. Made in the browser; nothing is sent anywhere.
- A note that starts like a spreadsheet formula (= + - @, a tab or a line return) gets a leading ' so a
  spreadsheet shows it as text instead of running it; plain numbers like -12.5 stay numbers.

### A short review after each trade
- When you sell the last contracts of a Desk trade, the "I sold some" box offers a short, optional review:
  Followed my plan? (Yes / Partly / No), What went right?, What would I change? It shows only once the contracts
  you enter would close the trade. "Add a trade" asks the same (CSV files may add `went_right` and `would_change`
  columns).
- "Followed my plan?" is your A / B / C grade read in words (yes = A, partly = B, no = C), so trades you graded
  before count as reviewed. The two answers are saved with the trade (`went_right`, `would_change`, 200
  characters each, checked by the tracker); trades without them are unchanged.
- The review shows in the Journal row (and the Journal search finds it) and in the trade's detail. Results adds
  "Reviews by week": closed trades, how many you reviewed, the share that followed your plan, and the P&L of the
  trades that followed it against the ones that partly or didn't.
- Journal: trades marked on the Desk say "marked on the Desk" instead of "desk".

### Size calculator on each signal card
- Each Desk signal card has an "Option price" box (filled with the card's buy limit) that says how many contracts
  fit your rules at that price: the most that keep the cost within your max a trade and the loss at your stop
  (−15% unless your rules say otherwise) within your max loss per trade, with the cost and the loss at the stop for
  that count and which limit capped it. When even 1 contract breaks a rule it says which one, in red.
- What you type stays put while prices update. The math is `WsUtil.sizeFor` (whole cents); the stop % now comes
  with the card's limits from `/api/desk-options`. It rounds the price and the stop to the option's tick exactly
  as the card does (shown as "stop $1.06"), so the box and the card's own count always agree (a test compares
  every price from $0.01 to $15).
  Information only: it places nothing.

### Last prices after the close
- Outside market hours the Desk's Signals rows and Watchlist show the last session's close and that day's change
  ("$680.56 close · −0.4%") in quiet grey instead of "–". It is labelled as the close (hover for the day) and never
  drawn like a live price; once the market opens, live prices come back. Before the open it is yesterday's close.
- From the daily bars the app already caches (`/api/last-close`, kept 10 minutes); the page asks only when the board
  changes or every 10 minutes, not on the 5-second loop.

### Click-through fixes (every button tested)
- The top bar now stays put when you scroll long pages (Results, Journal, the old Live Desk); before, it scrolled
  away with the search, bell and theme buttons, leaving a gap above the sidebar.
- Add a trade: problems are caught in the form's own words and the field is outlined ("Fill in Strike.",
  "Ticker: letters only, like NVDA.") instead of "missing exit"; tighter header; Sold-at time marked optional.
- Journal: trade names no longer wrap over four lines; quieter Remove buttons; Desk trades read "TSLA 400C ·
  Dec 24" like typed ones (Results too).
- Results: the breakdown tables (time of day, side, ticker…) line up with each other.
- Signals after the close say "market closed" instead of "WAITING · range building".
- Session recap: "through 1:00 PM ET (early close)" on half days; tighter title. Morning brief: a board of only
  index funds says so instead of "your board is empty"; countdowns over a day read "in 5 days 20h".
- A tab icon on every page (no more 404 for it).

### One live connection for the Desk
- The new Desk now follows one live connection (`/api/stream`, Server-Sent Events) for live prices, held
  options, today, lean and market context, instead of five timers. The server checks each feed at the same pace
  as before, only while a Desk is open, and sends only what changed; a page that reconnects gets what it missed
  (last 500 events) or a fresh copy. A ping every 15 s keeps the line honest.
- If the connection drops, the header says "reconnecting…" (a ⟳ on phones). It retries at 2, 5, 15, 30, then
  every 60 s, and after two failures the old timers take over until it is back. Hidden tabs close the connection.
- Each feed runs on its own thread, so a slow one (today's summary, market context) never holds up live prices;
  the 60-second feeds are sent every time, so "checked h:mm" keeps moving on a quiet market.
- Tests: the Plays page test no longer reads the real price cache (it could fetch and save today's bars on the
  first run of a day).
- Options flow, Plays and the old screens still check on their timers.

### Layout checks
- Checked the new Desk (Desk, Journal, Morning brief, Results) and Options flow at 360, 560 and 900 px wide:
  nothing runs off the side.
- Phones: the bottom bar now has short words under its icons (Desk, Stats, Log, Brief, Recap, Old, Flow, News,
  Health).
- High-contrast (forced colours): status dots keep their colour, and pills, buttons and cards keep a border.

### Display settings
- The bell's Settings view adds a Display section (this browser only, applies at once): Calm motion turns off
  moving and fading effects on the new Desk even when macOS allows motion; "Show my time beside ET" adds your
  Mac's time to the header clock when it isn't New York time. Every other time stays ET, like the market and
  your rules.

### IV by expiration
- Old screen › Trade card (calls or puts): an "IV by expiration" table for the stock (nearest 8 expirations
  within 60 days): days, at-the-money IV and the move each prices in, with one sentence comparing the front
  expiration with the 30-day IV ("Front (Dec 24) IV 13.6% is 4.7 pts below the 30-day 18.3%"). An expiration
  ending today, or a front IV 15+ points over the 30-day, is called out. /api/iv-term, cached 10 minutes.

### Watchlist starter packs
- Under the Desk watchlist: Starter packs (Core indexes, Big tech, Chips and AI, Rates/gold/oil/dollar, Banks
  and energy, Health care). Pick one to see which tickers it would add (and which are already on the board),
  optionally also track them on Options flow, then press Add. Packs are kept until you remove them.
- The watchlist rail names board tickers that are waiting for live prices instead of saying the board is empty.

### Journal: since taken vs since the alert, activity grid, sorting
- An option you buy from a play ("I bought it") keeps that play and its alert price. In the Journal, each
  trade's P&L shows the move from your own entry, and for those trades also from the play's alert price
  ("+25.0% / alert +50.0%"), so you can see what the time to act cost. Earlier trades have only the first.
- Activity: a 12-week grid of the days you opened or closed a trade.
- Sort: Newest first, Oldest first, Biggest win, Biggest loss, Open first, Ticker A–Z, Ticker Z–A (sorts
  other than by date list every trade in one table with its date).

### Options flow: basis labels, coverage sentence, names table
- Every flow total now says what it counts and over what time, right beside it, from one function
  (flownames.basis): the tiles ("Last 15 min (1:50 PM–2:05 PM ET) · all reads"), the running chart
  ("Whole day, 9:42 AM–2:05 PM ET") and the names table.
- Under the chart, a plain coverage sentence: "Session so far · complete…", "Closed session · partial. No reads
  9:30 AM–9:44 AM ET. Totals leave those minutes out.", or that the day has no coverage record.
- Names today: every ticker recorded that day, split into bullish and bearish names by lean (call premium net
  minus put premium net), with calls net, puts net and reads, the share the top rows hold and "+N more", and an
  "Only my board" filter. Click a tracked ticker to open it.
- Flow here comes from one-minute option-chain reads, not single prints, so there is no "n fills" grouping;
  the page says so.

### Calendar block and Sources & freshness
- Morning brief: a Calendar card with a five-trading-day strip (event counts, how many are high impact,
  earnings on the board, "Quiet" days), the next release with a countdown, the chosen day's releases marked
  Released or Upcoming with their impact, and earnings on your board. Tabs: All, Economic, Earnings. The
  calendar keeps dates and times only: no prior or expected values (it says so).
- Morning brief: a Sources & freshness panel (/api/sources) listing every feed by section (market strip, index
  lean and tape, key levels, options flow and plays, headlines and earnings, calendar, alerts), each with its own
  last-update time and Fresh / Stale / Market closed / Unavailable. Each time is when that source last updated,
  never when the page loaded.

### Alert settings and new alert kinds
- The bell has a Settings view: switches per alert kind, a calendar lead time (1, 4, 12 or 24 hours), a Play test
  sound button (one fixed system sound) and Cancel / Save. Saved to trader/tracker.json; other keys are kept,
  unknown keys and bad values are refused.
- New alerts, checked once a minute and sent through the live watcher (privacy, the alerts list) when it runs:
  held option first at +30% from entry (then +50%, +100%; market hours), major release within the lead time,
  earnings for a stock on the board within the lead time (on by default; the earnings list refreshes itself
  every 6 hours); SPY / QQQ / IWM within 0.2% of a key
  level (once per level a day) and the index lean changing side (off by default).
- At most one alert per ticker and kind every 15 minutes, including new-play banners; BUY, SELL, stop and feed
  alerts are never held back. Sent alerts are kept in trader/state/desk_alerts.json so a restart doesn't repeat them.
- "Only tickers on my board" limits new-play banners to the board. Results: plays that passed every Prime check
  but were posted during a pause get their own "Prime paused" row in Behind the hit rates.
- Held alerts are per day: a jump straight to +105% sends +100% only, never the lower steps after it.

### Tape state, Prime pauses, alert clusters, lean cooldown
- Desk: a "Tape" chip (Normal, Chop, Macro window). Chop = the index lean flipped 2+ times in 30 minutes or 3+
  times in the session; macro window = a high-impact release's news window. The lean is marked "New" for its
  first 45 minutes. VIX shows its tier: under 13 quiet, 13-20 normal, 20-25 elevated, 25+ volatile.
- Prime tags (never the plays) pause in chop, in a macro window and at VIX 25+. A play that would have been Prime
  is tagged "Prime paused: chop" (or the other reason), so the edge report can show whether the pause helps.
  Each play stores the tape state at its alert.
- New tags: "opposite-side alert within 5 min" (a call and a put on the same ticker, on both plays) and "several
  alerts within 5 min" (repeats on the same side). Today's open plays say when the market lean has turned
  against or with them since the alert.
- Results: the engine scorecard adds "Index lean, no straight reversals" (lean_cooldown): after a side, a straight
  move to the other side shows Neither for one bar first. Only scored; the Desk lean is unchanged. Over the last
  60 sessions a straight reversal happened once, so expect it to match the plain lean.
- Behind the hit rates adds Index and Single names rows (index list: SPY, QQQ, IWM, SPX, SPXW, XSP, NDX, NDXP,
  RUT, DIA).

### Trade plan details on each play
- The play detail shows the alert's premium, and for open plays in market hours a spread-and-chase check: bid /
  ask with the spread, the midpoint against the alert's entry, and a "Wide spread" (over 10%) or "No bid" cue.
- New plays keep their alert-time quote, the chart read's numbers and the bar they came from. The setup read adds
  the stock invalidation level (VWAP at the alert, "Holding" or "Crossed 10:05" from completed 5-minute closes,
  and how far away it is), the chart read split into Support and Counterpoint, and when the evidence was observed,
  received and written. Plays posted before this version don't have these parts.
- The best bid and the highest trade since the alert are recorded and shown side by side (a trade printed before
  the alert doesn't count): the bid is what you could have sold at, the midpoint is what the peak uses.
- Playback text uses the same honest rounding; a same-day play's detail says Final after the close.

### Five more pace cues (plays and held options)
- Post-peak collapse (reached the target, now 75%+ under the entry), Near zero (across sessions, $0.10 or less),
  Deep drawdown (across sessions, 75%+ under), Play invalidated (60 minutes in, 30%+ under, never reached the
  target) and Stall watch (across sessions, 20%+ under, no target yet). Plays measure against +25%, held options
  against your take-profit (+30% by default). Thresholds are settings (`cue_collapse_pct`, `cue_near_zero_usd`,
  `cue_deep_pct`, `cue_invalidated_min`, `cue_invalidated_pct`, `cue_stall_pct`); bad values fall back to the
  defaults. Loss cues are checked first and show in the card badges in the shared order.
- A same-day play counts as final at the close (1:00 PM on early-close days): no more "Expires today" after it.

### Behind the hit rates; honest percentages; quote states
- Plays → "Behind the hit rates": same-day plays and swings shown apart (never added together), each with
  All / Calls / Puts / Prime / Not Prime: your take-profit (+30%) reached before your stop, how far the plays that
  reached +25% fell first (0 to -10, -10 to -20, -20 to -30, -30 to -50, -50%+), how long their peaks took (0-5 min
  to 2 h+), for swings the day the peak came (D+0 to 8+), and a stop table re-scoring the same plays with 10, 15,
  20, 30 and 50% stops. It says how many were measured, left out for a gap, and that open plays can still rise.
- A percentage just under a milestone is never rounded up to it: 24.96% shows as 24.9%, not 25% (also under 15,
  30, 50, 55, 80 and 100). Same rule in the Python text and on every page.
- Plays carry a quote state (Waiting, No quotes, Quote paused, live, Final) and every card's badges follow one
  order (`playbadges.BADGE_ORDER`): quote state, loss cues, time-stop, against the lean, expires today, Prime,
  press, swing day, then the rest. A stale quote is never hidden behind a green badge. Held cards say "No quotes"
  instead of a number when there is no price.

### More tickers for options flow
- Flow now also reads SPY, QQQ, IWM and your board (held, today's plan, morning focus, watchlist, callouts)
  after your own list, up to 12 tickers in all (`flow_max`, at most 30; `flow_auto: false` reads only your list).
  The Options flow page shows them under "Also read automatically", each with where it came from.
- A ticker you remove with x stays out of the automatic part until you add it back by hand. Removals made before
  this version are read from the audit log once.
- When Yahoo pushes back, only your own list is read for 15 minutes, and the page says which tickers were skipped.
- Plays come from every ticker read, so expect plays on index funds and board names too.
- Fix: the Yahoo back-off file is looked up when used, not fixed when the app starts (so tests can't write the
  real one).

### Key levels v2, measured beside v1
- Each key-levels card now also works out a candidate "v2": walls, flip and regime from every expiration within
  45 days (up to 12; open interest already weights them), contracts quoted under 3% or over 300% implied
  volatility left out, the expiring chain left out after 12:00 on its expiry day, and max pain from the next
  expiry after 12:00. It records which expirations went in and how many contracts were dropped. A v2 failure never
  touches the card; everything on screen and every filter still uses v1.
- The morning snapshot (before 9:30) now keeps both versions' walls, flip and max pain, so a later rebuild can't
  change what is scored.
- Results → "Which reads help" has a v1 vs v2 table, scored only on days with both: next-hour range in positive
  vs negative gamma (same hour of day), stalls at the walls vs at the wall mirrored across the open, and the close
  ending nearer max pain than the open. A verdict waits for 20 sessions; switching to v2 is a manual step.
- A 9:00 build never meets the noon rules, so the comparison mostly tests the extra expirations and the IV cleanup.

### Chart check waits instead of blocking; tighter straddle rule
- A burst that passes every read except the chart now waits up to 20 minutes for it (`chart_wait_min`; a new
  chart-blocked burst on the same contract starts the wait again). When a completed 5-minute close turns
  supportive it goes through the checks again and posts with the contract's price at that moment as entry,
  tagged "chart confirmed late". Otherwise the log says "chart never confirmed". Blocked-at-first shadows are
  still kept, so the shadow table shows what waiting costs or saves.
- The chart read's "open" is now the first 5-minute bar's average price instead of its first print, so an
  opening spike doesn't decide the day (`chart_rule`: first_bar, or vwap for VWAP alone, or strict for the old
  rule). Every play stores the read under all three rules (`chart_rules`).
- Straddle drop only for a call and a put at the same strike, premium within 0.8-1.25x, same side, together 60%+
  of the ticker's premium that minute. Looser matches post with a "possible pair" tag, and the old rule's verdict
  is kept as an "old rule: straddle" tag (`pair_rule: "old"` restores the old drop). On Dec 22-23 the old rule
  dropped about 700-840 bursts a day; the new one about 4.
- The Plays scan line counts how often each straddle rule fired and how chart waits ended.

### Macro calendar with impact levels
- New built-in releases: PCE (with consumer spending), national GDP estimates, PPI and retail sales from the
  official BEA, BLS and Census schedules through December 2027; jobless claims (Thursdays), ISM manufacturing and
  services, and Fed minutes made by their usual rules (see `events.py`). Dec 23's PCE and GDP and Dec 24's
  claims were missing before.
- Every event has an impact: high (Fed, CPI, jobs, PCE, GDP, PPI) opens the no-new-plays news window; medium
  (retail sales, ISM, Fed minutes) only tags a play ("near …") so the edge report can measure it; low (claims)
  is shown and left out of the short upcoming lists.
- Desk: "Next 24 hours: <release> · <impact> · in 12h 49m". Morning brief shows impact, and its next release
  skips one that has already happened today. `trader/events.json` accepts the new kinds.

### Fixes
- Saving a JSON file from two threads at once (two pages loading the same price cache on a cold start) could
  fail with "no such file" and show "something went wrong" on a card. Each save now uses its own temp file.

### What the filters cost (shadow plays) and a random baseline
- Blocked flow bursts are now tracked in the background like plays, never shown as plays or alerted, in
  trader/shadows/<day>.json. Each keeps every reason that would have blocked it, so a filter's cost is read on
  the bursts it alone blocked. Fixed pick rule: one shadow per ticker, side and 15-minute slot (bursts fold the
  way plays stack, so twenty neighbouring strikes in one minute count once), the first 20 per reason per day, at
  most 150 a day (`shadow_max_per_day`). Bad quotes, the time window, repeats and bursts that would have folded
  into a posted play aren't tracked.
- Each time a play posts, the at-the-money call and put on the same expiry are tracked too, as the baseline the
  finder has to beat. Every play gets its own pair, outside the shadow cap. The posted-plays row
  only counts plays found in the flow on the days shadows were collected. Plays, shadows and baseline all store how far out of the money they were (`otm_pct`).
- Priced once a minute in the session from the chains the play pass already read, plus at most 10 more per pass;
  each record is priced until expiry or 7 days.
- Plays page: "What the filters cost · random baseline" compares +25% before the stop for posted plays, the
  baseline and each filter, judged only past 100 plays. It needs weeks of sessions before it says anything.

### Keep the Mac awake in market hours
- While the app runs, macOS's `caffeinate -i` stops idle sleep from 9:00 until 15 minutes after the close on
  trading days (it ends with the app). Closing the lid still sleeps. Turn off with `"keep_awake": false`.

### Coverage and retries
- Index key levels are tried again every 5 minutes from 9:00 to the close when the 9:00 job (or a later try)
  failed, in their own background thread, so a morning network error no longer leaves the day without levels.
- A failed refresh never replaces a good saved card: the card stays, with "Refresh failed at …; next try in 5 min".
- The gamma scorecard only scores a regime worked out before the open. A card rebuilt later in the day carries the
  morning regime forward (`premarket`), so a late refresh can't change what is scored.
- Option flow: a ticker with no good read for 5 minutes while collecting sends one notice (on the live alerts list
  and as a notification), and one when it reads again. Quiet contracts don't count; failed reads do.
- Plays page: "Price record missing 11:08–12:55, …" lists the minutes today when no open play got a price.
- A pass that comes 5+ minutes after the last one inside the session (the app wasn't running, usually because
  the Mac slept) sends one notice with the missed minutes.

### Peaks stop at the close
- Play and held-option paths now count only prices stamped inside a regular session: 9:30 up to the close (1:00
  PM on early-close days), never on weekends or holidays. After-hours quotes on contracts that have stopped
  trading (or expired) were being counted as peaks. **Past peaks shrink after this update**: a 0DTE call that
  showed +331% at 4:18 PM now shows its real +247% at 3:52 PM. Stored files are not rewritten; the cut is applied
  whenever a path is scored, so history is corrected too.
- The play sampler and the held-option recorder stop taking prices after the close.
- A play or trade whose price record has a gap over 10 minutes anywhere in the session (the app or the data
  stopped) is marked and left out of hit rates, like an unpriced one; Results and the plays edge table say how
  many. A trade with no price inside a session is unpriced, never a 0% peak.
- Each outcome now carries `last_tradable_at` and `gap_min`.

### Flow audit trail
- Each tracked ticker gets a daily audit beside its flow files (`trader/flow/<day>/<SYMBOL>.audit.json`): the
  rule version (`flow-rules-2026-12-23`), the method (`chain_diff`: new volume between two looks x last price x
  100), the source and whether it is delayed, every minute the collector read (per expiration, session minutes only), failed reads with their error,
  and how often the running totals had to restart. It is a separate file rather than a header line in the
  `.jsonl`, because it changes all day while the flow lines are append-only.
- It also counts how each traded row's buy / sell side was decided: from a usable quote, from the price change
  (no quote, or a crossed one), with a very wide spread, or not counted because Yahoo served an older copy. It
  only counts: flow numbers and the plays scanner's inputs are unchanged.
- Options flow shows one coverage line: complete or partial, the minutes read, any gaps, failed reads, the share
  of rows sided from quotes and the rule version. A day that started recording before this update shows as
  partial.

### Freshness v2 and coverage
- Every freshness stamp now also says how old the number is (`age_s`), when it turns stale (`stale_after_s`), how
  it arrived (`via`: rest or stream), whether the source runs behind (`delayed`) and, when it isn't fresh, why in
  plain words (`reason`): "Market closed: last session shown.", "Last value is 12 min old.", "Yahoo asked us to
  slow down; trying again in 40 s." The server works the age and state out again when it serves a cached page, so
  a number can't look fresher than it is. Old saved stamps still load.
- The index lean, opening-range chart, key levels and morning brief show the reason next to a number that isn't
  fresh, and mark Yahoo data as delayed.
- Morning brief, session recap and the Today strip carry a `coverage` block per section (observed / partial /
  pending / unavailable, with counts): pre-market before 4:00 AM is pending, not missing; a recap for a session
  still open is pending. The Today strip has no market numbers, so its coverage is always observed.
- Freshness limits for later use: quotes 75 s, options flow 5 min, sector reads 15 min (`freshness.py`).

### Which reads help (engine scorecard)
- Results gets a "Which reads help" table: the app's own market reads scored against what SPY and QQQ did next,
  each beside a plain baseline. Index lean (30- and 15-minute range) against "the side of the first 30 minutes";
  gamma regime (positive says a smaller day than the last 5, negative a bigger one) against "yesterday's range";
  ROOM TIGHT and STRETCHED, recorded when an options card shows the tag and scored 60 minutes later.
- Reads are taken every 30 minutes (10:00 to 15:30) so the windows don't overlap; right = the average SPY/QQQ move
  went the read's way by at least 0.05% after 30 minutes (60 minutes shown too). "Neither" is no read; a slot with
  no later bar is unscored, never wrong. Rates carry Wilson 95% ranges.
- Verdict: Collecting until 20 sessions and 100 scored reads; then Helps / No better / Worse by whether its range
  sits above, overlaps or sits below the baseline's. The lean's baseline is scored on the same slots where the
  lean made a call, so both rates cover the same moments. The lean is replayed from about 60 days of 5-minute bars, so
  it has a score from the first run; finished days are saved in `trader/engines/` and kept.
- `track.py engines [--json]`, `/api/engine-scores`. Information only: no score changes a signal.

### Journal, money stats, expiry switch, chart sizing
- Journal on the new Desk: every trade in your journal (stock and option) plus open option positions, newest
  first, grouped by day with each day's P&L; search and an All / Options / Stock filter; option trades open in
  the trade drawer. A trade you typed in or imported from a CSV can be removed (Remove, then confirm); fills and
  trades the tracker recorded can't. Each removal is written to the change log.
- Results: biggest drop of your running P&L from a high (and the day it bottomed), how far below your high you
  are, losses in a row now and the longest run (closed trades in the current view; open positions left out,
  repeats kept), and a "Trade number of the day" breakdown (numbered before any filter).
- Expiry switch for the option picks: Next (the default, unchanged) / 3d+ / 7d+ picks the first expiration at
  least 3 or 7 calendar days out. On the new Desk's Signals card, the Live Desk's top bar (shared setting), the
  strikes dialog, and the options ticket on the Tracker screen (Weekly only). Options flow gets Nearest / 3d+ /
  7d+ buttons that set the tracked expiration. Your rules are unchanged.
- Charts: the opening-range and index-lean charts draw at their real width, so labels stay readable on any
  screen (fewer time labels on a phone). Live Desk candles: a line further than 1.2x the candles' range is
  pinned to the edge with an arrow instead of squashing the candles, and once the session has 6 candles only the
  last 30 minutes of pre-market are kept.

### Palette, day strip, alerts, add a trade, morning brief (phase 5)
- Go to (⌘K, Ctrl+K or `/` when not typing): jump to any screen, open any ticker's chart (board or not), or
  add a trade. Arrow keys, Enter, Esc; focus returns where it was.
- Day strip on Results and Session recap: the last 10 weekdays with your trade count on each, holidays shown
  closed, ‹ › a week at a time. On Results, picking a day shows only that session (pick it again or "All days"
  to go back); the range buttons clear it.
- Alerts panel under the bell: today's alerts from `trader/live_alerts.jsonl`, newest first, with whether macOS
  took the banner and whether it was spoken (alerts from before this change say "not recorded"), the price
  feed's state now, and a note when the feed stopped and never came back. When and what the watcher alerts on
  is unchanged; it now only records the banner/voice result.
- Add a trade (Results, or Go to): a closed long call or put by hand, or a CSV of them (template download, up to
  500 rows, 128 KB). Each trade's id comes from what it is, so the same file imported twice adds nothing; bad
  rows are listed by line. They show in Results as "unpriced" (no recorded bid path). Open positions still go
  through Mark taken on the Desk.
- Morning brief (#brief): today's rules with an early-close flag, the next Fed/CPI/jobs release and other
  calendar days, earnings in the next 7 days for your board with the implied move (at-the-money straddle on the
  first expiry after the report; timing only when the date is confirmed; "unavailable" when the options have no
  bid/ask), SPY/QQQ/IWM flip, walls and the week's expected-move band, pre-market gaps, and where each number
  comes from.
- Fix: a key-levels card saved by an older version of the app (no build time) is worked out again instead of
  failing (QQQ showed "something went wrong").
- Not built: overnight notes (no source), a Journal view on the new Desk.

### Results, trade detail and session recap (phase 4)
- **Recording (starts with your next trade):** from the moment you mark a trade taken on the Desk, the option's bid
  is saved once a minute until 4:00 PM on the day of your last sell (`trader/trade_paths/`, kept 45 days). The
  live watcher records all session whenever the app is running (no Desk tab needs to be open; with the app
  closed nothing is recorded). When you mark it taken the server also saves
  the context: session window, SPY gamma regime, index lean and its rule, the stock's opening range and chase
  limits, nearest walls, and the cost against your per-trade limit. Anything it can't read is listed as missing.
- **Per trade, at the bid:** peak, low before the peak, time to peak, which of your sell-ladder steps it reached
  (+30 / +55 / +80, from your rules), whether the −15% stop came first, and whether the stop cut a winner (it
  dipped to the stop, then ran past the first step by 4:00 PM). Saved into the journal at the close and again
  after 4:00 PM, so results outlive the path files.
- **Results view** (`/workspace#results`): steps reached and stopped, each with k/n and a Wilson 95% range
  (6/9 → 35.4–87.9%), a small-sample flag under 10 trades, outcome mix, stop-cut-a-winner count, median time to
  peak, median peak ÷ dip, P&L, the trade list with each path, and breakdowns by 30-minute entry bucket, side,
  index vs single name, ticker and grade. Filters: today / 5 / 20 sessions / all, side, index or single, grade.
  The same contract again within 15 minutes stays in the list and P&L but counts once in hit rates. "Stopped"
  means the bid hit your stop before your first step, even if it ticked up first.
- **Trade drawer:** milestone track, playback (entry, low before peak, steps, peak, each sell), why and grade,
  context at entry, and your rules checked at that moment (window, cost, chase limit, with the lean).
- **Session recap** (`/workspace#recap`, from 4:05 PM; ‹ › for earlier days): tiles (trades, won, P&L, rules
  broken), trades grouped by how far they ran, SPY levels touched and when, and the index lean.
- Known gaps: trades from before this change, broker imports and manual trades have no path, so they show as
  "unpriced" (counted, never as a 0% peak). Option bids come from free, delayed Yahoo chains, about a minute
  apart. SPY levels in a recap use the saved levels, and SPY bars exist only for the last few sessions. No
  1-minute stock chart in the drawer yet.

### New Desk page (wireframe B1, alongside the old screens)
- **`/workspace`**: one page with a top bar (market open / closed, ET clock, colours), a sidebar that collapses,
  today's guardrails (trades, day P&L against the lock, losses in a row, per-trade limits) and the session window.
- **Market regime row:** SPY gamma regime and distance to the flip, the index lean and since when, trend / chop
  day, VIX. Each says "last session" or "unavailable" instead of showing an old or empty number as current.
- **Opening-range chart** for SPY, QQQ, IWM or any board stock, as candles or a line: the range shaded, range
  high / low, VWAP, chase limits, previous close, gamma flip, walls and max pain, the lean lane under it, levels
  off the chart named below it, a crosshair you can move with ← → (Home / End, Esc), and a text summary for
  screen readers. Data from the new `/api/orb` (Yahoo 5-minute bars, delayed).
- **Signal cards** for board stocks at a trigger: the reason, the picked contract, its cost and max loss, the
  context tags, and "Mark as taken" / "Skip + reason". These only record what you did; nothing places an order.
  A contract over your per-trade limit says so and can't be marked. Locked days show LOCKED instead.
- **Holding** cards priced at the bid with a sell-ladder bar (stop, +30 / +55 / +80 steps, where you are now),
  best %, time in trade, the pace note and stop / flat-by warnings. Right rail: Key levels card and watchlist.
- Light and dark, phone to wide screen. The old Tracker and Live Desk pages are unchanged and still there.
- The Key levels card's styles moved into `levels.js` so both pages can use it. `/api/desk-context` now also
  returns the VIX level.

### Index lean timeline (phase 3)
- **Live Desk:** an Index lean card shows SPY across the session, a Calls / Puts / Neither lane under it (paler
  for half weight), a marker at every change and a Reads list: one line per change naming the rule that fired.
- Rules (`tradectx.RULES`), checked on each completed 5-minute bar after the opening range: R1 calls when SPY and
  QQQ are both above VWAP and their range high; R2 calls at half weight when one is and the other is in between;
  R3 / R4 the same for puts below VWAP and the range low; R5 neither and sit aside when they point opposite ways;
  R6 neither when both are in between. The options card's COUNTER-TREND / WITH LEAN tags use the same rules.
- Weekends and holidays replay the last session, marked stale. Data: Yahoo 5-minute bars (delayed).
- Known gaps: the lean ignores options flow and dealer gamma (by design for now); no 30-minute choppy-tape flag.


### Key levels and data honesty (phase 1)
- **Key levels card** on the Tracker page for SPY, QQQ and IWM: gamma regime, distance to the flip, put-wall to
  call-wall corridor, a ladder of levels within ±0.30% (dashed beyond), max pain and the 7-day expected-move band.
- Levels are estimated once each weekday at 9:00 from free, delayed option chains (open interest updates
  overnight) and saved in `trader/levels/`. A refresh button reads them again. Distances follow the live price.
- **Freshness:** each value carries its source, its data time and fresh / stale / unavailable. Weekends and
  holidays show the last session as stale. Missing data shows "unavailable", never 0.
- **Live Desk chart:** previous close, gamma flip and walls drawn as lines; levels outside the chart are named.
- Data: Yahoo option chains and daily quotes. Known gaps: walls and flip are estimates and can differ from paid
  sources; the line/candles toggle and keyboard crosshair are not built.

### Context on trade and held cards (phase 2)
- Options cards show ROOM TIGHT, STRETCHED or INSIDE EM, COUNTER-TREND or WITH LEAN, EXP TODAY and the
  SPY/QQQ index lean. Tags never change a signal or verdict.
- Live Desk: SPY gamma chip in the top strip and a gamma chip per stock read with the trend/chop chip.
- Held options: one pace note (drawdown, air-pocket, press zone, time-stop), +30/+55/+80 milestone dots, best %
  and time in trade.
- Held options are priced at the bid (what selling now would get), so P&L, pace notes and the stop alert are
  fill-realistic. The stop can fire a little earlier than before when spreads are wide.
- Known gap: the index lean needs the opening range, so it is blank before 10:00.
