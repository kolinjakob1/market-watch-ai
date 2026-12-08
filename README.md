# HustleWatch

Sports is on demand. The scanner compares Polymarket US moneylines against at least three fresh, margin-adjusted book prices. When the existing three-credit scan budget has spare capacity, it also samples full-game NBA or men's college basketball half-point spreads and requires the exact same team, line and overtime scope at three books. No nearby lines, pushes, or missing odds are substituted.

The report starts with BUY or NO BUY. Prospective BUYs need at least 2¢ of modeled edge after fees and a further buffer, and must pass a fresh exchange re-quote without losing book freshness. Games are deduplicated. Up to three price-watch rows can be labeled PASS and are not buy alerts. NFL non-equivalent tie treatment and soccer three-way are never BUYs. Estimates are not a guarantee and the scanner does not execute trades.

Live monitoring uses bounded public quote concurrency. Reference feeds remain under the existing three-credit and paced 500-credit budget.

## Robinhood stock alerts

The stock workflow sends a Telegram report once each weekday, targeting **6:25 a.m. Pacific**, plus manual runs. It does not run the stock/options paper simulator, write the archived ledger, log in to Robinhood, or place orders. The combined report includes a read-only crypto spot section when manually run or scheduled. Holidays and other off-hours runs still rank historical stock movers rather than returning an empty status. The old standalone crypto paper workflow is paused; its ledger is retained. News and sports only run on demand.

The daily scan checks premarket gaps versus the previous daily close, recent 5-minute breakouts, relative and dollar volume, spread and price discipline, and SPY above premarket VWAP. It tries live SIP and falls back to live IEX if SIP is inaccessible or stale; it never treats delayed quotes as live. An alert also requires ticker-specific news, a closely timed SEC filing of the same type, and a fresh re-quote. Manual market-hours runs retain the regular-session filters; a daily run starting or finishing after the bell does not issue an opening BUY. SEC corroborates the disclosure type and time, not the quality of the event. The output gives an exact ceiling, observed quote/time, invalidation level and a 2R reference, with links. The crypto section uses completed five-minute breakouts, relative volume and live quotes from Alpaca and Coinbase, and covers six spot USD pairs. Each section handles upstream failure independently. Neither equity nor crypto data verifies Robinhood’s own quotes, availability or fills. Signals have no proven edge. The user decides and places any order manually.

If no setup qualifies or required data is unavailable, the report says NO BUY and explains why. Quotes and catalysts are never fabricated. The continuous cadence worker targets launch time; GitHub and provider delays can shift or prevent delivery, and there is no exact-time guarantee. Run `python -m unittest -v` for regression tests and `DRY_RUN=1 python robinhood_scanner.py` for a scan without Telegram.


Crypto runs the closed-five-minute-bar breakout strategy, allowing the last three completed candles (at most 15 minutes old) to accommodate delayed scheduled runs without chasing more than 0.8% above the breakout close, on BTC, ETH, SOL, AVAX, LINK, LTC, BCH, DOGE, UNI and AAVE USD pairs. Every scan sends prices and HOLD/WAIT/BLOCKED diagnostics instead of a once-daily heartbeat. Missing/stale data never creates an entry; an all-quote outage fails visibly. Its separate local $500 ledger keeps a $125 allocation cap, two-position cap, fees, stops, targets and cooldowns. Persistence runs even if Telegram fails. Paper BUY means a simulated position was recorded; it is not a broker order. A lack of qualifying breakouts is not repaired by forced fills.


## Scan clock

`cadence.yml` keeps one dispatcher running, instead of relying on a new GitHub cron event for each scan. It dispatches the combined stocks + crypto research scan once per weekday (06:22 Pacific for the 06:25 report). The sports and standalone news scans are manual only. The old crypto paper loop is paused; no ledger is deleted.

The first deployment uses a 90-second clock session to verify replacement handoff immediately. Subsequent sessions run 55 minutes and require an accepted self-dispatch before ending. An hourly cron at minute 11 provides recovery if a worker dies; it can still be late. Scanner API dispatch is retried, sustained dispatch failure fails visibly, and the existing Telegram failure workflow also watches the clock. Disable the Cadence Scheduler workflow in Actions to stop the clock and its queued successors.

This improves launch cadence but is not a real-time guarantee: GitHub runner queues, outages, handoff and data/Telegram latency can delay scans and delivery. Run creation, job start, scan start and alert delivery are different timestamps. The scheduler deliberately runs only while this repository is public, where standard GitHub-hosted Linux runners are free; changing it to private stops this scheduler rather than silently consuming continuous billed minutes. It does not change repository visibility. A separately hosted scheduler remains the durable option for strict uptime.

## News scanner prototype

`news_scanner.py` reads Alpaca's stock and crypto news endpoint with the existing Alpaca credentials. It requests the broad feed by default; optional `NEWS_SYMBOLS=AAPL,TSLA,BTCUSD,ETHUSD` narrows coverage. This is provider coverage, not all news on the internet or a direct MarketWatch.com integration. No new subscriptions are purchased.

Run **HustleWatch News Alerts** manually on main whenever needed. Leave **deliver** checked to send Telegram alerts, or uncheck for a dry preview. Legacy scheduler requests are ignored. Coverage can be delayed and remains provider-dependent.

Articles updated within the last hour are eligible, including corrections to older stories within the requested two-hour window. IDs plus update timestamps suppress duplicates. Accepted alerts are saved individually; failed sends remain eligible. A crash between Telegram acceptance and saving can repeat an alert. Backlog beyond ten carries forward only while it remains within the freshness window; this is not a lossless archive. Pagination beyond 1,000 articles or malformed responses fail visibly. No news is interpreted as a BUY or used to modify paper trades.

The dispatcher accepts in-flight legacy cursors, preserving the daily stock slot and dropping retired scanner slots. News state commits persist even after a partial delivery failure. Run `python -m unittest -v` for feed validation, pagination failure, duplicate/update handling, partial delivery retries, batch limits, dry-run isolation, cadence migration and paper strategy attribution.

### Review notes (2026-11-02 UTC)

Crypto currently includes breakout, trend and small exploratory paper entries. Exploration is capped at $20 allocation and $1 planned risk; ordinary entries retain the $125 allocation/$5 planned-risk caps. These are distinct research strategies; five closed trades do not establish profitability. New position and exit records retain strategy metadata; older records remain unattributed (`legacy_unknown` on exit) rather than guessing their strategies. Do not infer live returns from paper results.

Historical stock/options coverage was a 30-symbol watchlist using IEX with entitlement-dependent OPRA. Sports discovery is much broader than matched book coverage: in the checked 01:22 UTC run, 1,705 discovered markets produced 39 matched games, ten reported candidates and zero qualifying BUYs. Reports now include counts for missing exact matches, assessed games below the edge cutoff, and matched-market rejection reasons. Checkout and setup-python now use current v7 releases to remove deprecated runtime warnings. No risk thresholds were changed for this prototype.


### Sports quota protection (December 2026)
Sports is manual-only via the Sports Odds Scanner workflow. The cadence worker no longer launches sports scans, and legacy bot-triggered runs exit before API calls. Each manual scan checks the provider's credit headers on the free sports catalog endpoint, allows at most three US league/market credits, and paces total usage to 14 credits per UTC calendar day (unused allowance carries forward in the month). Missing usage headers block paid-credit requests. The report includes remaining credits. Headline alerts are manual-only; the old paper crypto loop is paused. No paid plan or private Polymarket API key is required for this public-market-data scanner.

The 20-minute schedule does not alter the five-minute candle strategy or its freshness checks. Signals may be missed and simulated exits can be delayed between scans; no broker orders are submitted.

### News catalyst filter
News alerts now require a recognized catalyst and at least one active, tradable US-exchange equity from Alpaca's asset catalog, or a supported crypto symbol for crypto catalysts. This is not a guarantee of Robinhood availability or penny-stock price. Headlines are classified by conservative keyword rules, with uncertainty and verification guidance, Pacific timestamps, and source links. General news and unverified listings are omitted. The scanner does not predict price moves or make entry recommendations. Feed and listing coverage are provider-dependent; asset catalog failure is reported instead of silently broadening the filter.

### Focused sports coverage
Manual sports research covers NBA, men's college basketball, NFL, and identifiable men's soccer as data allows. The three-credit cap reserves one reference feed per available category. Soccer league keys rotate on delivered scans; all recognized exchange leagues are discovered, but only one soccer league's reference odds are fetched per scan. NCAA lower divisions, NAIA and junior college are discovery-only if identifiable and not independently supported. Soccer three-way regulation-time book consensus is shown separately without comparing it to binary exchange contracts. All three categories have explicit coverage counts and unrated exchange examples; unsupported or ambiguous league labels are excluded. No automatic wagering or new subscription.
