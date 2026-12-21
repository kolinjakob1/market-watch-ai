"""Read-only U.S. stock alerts; never place orders or read/write a paper ledger."""
import math
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

from news_scanner import classify
from opening_asset_scan import crypto_report, latest_stock_watch
from paper_engine import BAR, EASTERN, date, number, quotes, signal
from scanner import ScannerError, request_json, required_env, send_telegram, telegram_token

PT = ZoneInfo('America/Los_Angeles')
DATA = 'https://data.alpaca.markets'
CLOCK = 'https://paper-api.alpaca.markets/v2/clock'  # calendar/status GET only
SEC = 'https://data.sec.gov/submissions'
DEFAULT = ('AAPL,NVDA,TSLA,MSFT,AMZN,META,GOOGL,AMD,AVGO,NFLX,PLTR,COIN,MSTR,'
           'HOOD,SOFI,INTC,MU,UBER,BABA,JPM,BAC,XOM,COST,WMT,DIS')
BASELINE = 'SPY'
ETF = {'SPY', 'QQQ', 'IWM', 'DIA', 'SMH'}
FRESH = timedelta(seconds=90)
CENT = 100
MAX_ALERTS = 3


def watchlist(raw):
    values = list(dict.fromkeys(s.strip().upper() for s in raw.split(',') if s.strip()))
    if not values or len(values) > 35 or any(not re.fullmatch('[A-Z]{1,5}', s) for s in values):
        raise ScannerError('Invalid stock watchlist')
    return [s for s in values if s not in ETF]


def next_window(now, target):
    return now.astimezone(PT).replace(hour=6, minute=target, second=0, microsecond=0)


def get_bars(get, symbols, start, as_of, feed='iex'):
    page = get(DATA + '/v2/stocks/bars', {'symbols': ','.join(symbols), 'timeframe': '5Min',
               'feed': feed, 'limit': 10000, 'start': start.isoformat(),
               'end': (as_of - BAR).isoformat()})
    if page.get('next_page_token') or not isinstance(page.get('bars'), dict):
        raise ScannerError('Incomplete Alpaca bars')
    return page['bars']


def read_news(get, symbols, now):
    params = {'symbols': ','.join(symbols), 'start': (now - timedelta(hours=30)).isoformat(),
              'limit': 50, 'sort': 'desc', 'include_content': 'false'}
    articles, seen = [], set()
    for _ in range(5):
        page = get(DATA + '/v1beta1/news', params.copy())
        if not isinstance(page.get('news'), list):
            raise ScannerError('Unexpected Alpaca news format')
        articles.extend(page['news'])
        token = page.get('next_page_token')
        if not token:
            return articles
        if not isinstance(token, str) or token in seen:
            break
        seen.add(token)
        params['page_token'] = token
    raise ScannerError('Incomplete catalyst news coverage')


def quote(snap, checked, session_open):
    q = quotes(snap, checked, session_open=session_open)
    stamp = date((snap.get('latestQuote') or {}).get('t'))
    return q if q and stamp and checked - stamp <= FRESH and q[0] < q[1] else None


def news_evidence(articles, symbol, now):
    positive, negative = [], False
    for a in articles:
        if not isinstance(a, dict) or a.get('symbols') != [symbol]:
            continue  # multi-name roundups are not ticker-specific evidence
        published = date(a.get('created_at'))
        if not published or not timedelta(0) <= now - published <= timedelta(hours=30):
            continue
        title = ' '.join(str(a.get('headline', '')).split())
        verdict = classify(title)
        adverse = re.search(r'\b(?:downgrad(?:e|es|ed)|cuts?|lowers?|miss(?:es|ed)?|'
                            r'reject(?:s|ed)?|dilut(?:ion|ive)|suspends?|recall|warning)\b', title, re.I)
        if adverse or (verdict and verdict[1] == 'Potentially bearish'):
            negative = True
            continue
        u = urlsplit(str(a.get('url', '')))
        if (verdict and verdict[1] == 'Potentially bullish' and u.scheme == 'https'
                and u.hostname and not u.username and not u.password):
            positive.append((published, verdict[0], title[:145], u.geturl()[:300]))
    return sorted(set(positive), reverse=True), negative


def get_sec_map(get):
    payload = get('https://www.sec.gov/files/company_tickers.json')
    if not isinstance(payload, dict) or not payload:
        raise ScannerError('SEC issuer list unavailable')
    return {str(r.get('ticker', '')).upper(): r.get('cik_str')
            for r in payload.values() if isinstance(r, dict) and isinstance(r.get('cik_str'), int)}


def sec_evidence(get, cik, kind, published, now):
    """Corroborate event type/timing, not its positive interpretation."""
    if not cik or kind not in ('Earnings / estimates beat', 'Contract award'):
        return None
    item = '2.02' if kind == 'Earnings / estimates beat' else '1.01'
    payload = get(f'{SEC}/CIK{cik:010}.json')
    rows = payload.get('filings', {}).get('recent', {})
    form, times, items, accessions = (rows.get(k) for k in
                         ('form', 'acceptanceDateTime', 'items', 'accessionNumber'))
    if not all(isinstance(v, list) for v in (form, times, items, accessions)):
        raise ScannerError('SEC recent-filings data incomplete')
    for f, stamp, codes, accession in zip(form[:25], times[:25], items[:25], accessions[:25]):
        t = date(stamp)
        if (f == '8-K' and t and item in {code.strip() for code in str(codes).split(',')}
                and re.fullmatch(r'\d{10}-\d{2}-\d{6}', str(accession))
                and timedelta(0) <= now - t <= timedelta(hours=36)
                and abs((t - published).total_seconds()) <= 4 * 3600):
            compact = accession.replace('-', '')
            return f'https://www.sec.gov/Archives/edgar/data/{cik}/{compact}/{accession}-index.html'
    return None


def setup_levels(q, setup):
    bid, ask = q
    _, close, vwap, _ = setup
    ceiling = math.floor(close * 1.003 * CENT) / CENT
    if (ask < 5 or (ask - bid) / ask > .0025 or bid <= vwap
            or bid < close * .998 or ask > ceiling):
        return None
    stop = math.floor(min(vwap, ceiling * .991) * CENT) / CENT
    risk = ceiling - stop
    if not .008 <= risk / ceiling <= .025:
        return None
    target = math.ceil((ceiling + 2 * risk) * CENT) / CENT
    return ceiling, stop, target


def premarket_setup(rows, snap, now, start):
    # IEX can skip thin intervals. Require sufficient trading and continuous
    # confirmation in the last three completed buckets, not a 21-bar RTH pattern.
    expected = start + ((now - start) // BAR - 1) * BAR
    clean = {}
    for row in rows:
        t = date(row.get('t'))
        if not t or not start <= t <= expected or (t-start) % BAR != timedelta(0):
            continue
        vals = tuple(number(row.get(k)) for k in ('c','h','v','vw'))
        if not all(vals) or t in clean:
            return None, 'invalid extended-hours bars'
        clean[t] = vals
    ordered = [clean[t] for t in sorted(clean)]
    if len(ordered) < 6 or any(expected - i * BAR not in clean for i in range(3)):
        return None, 'thin or stale premarket bars'
    prev = snap.get('prevDailyBar') or {}
    p_close, p_time = number(prev.get('c')), date(prev.get('t'))
    if not p_close or not p_time or not 0 < (now.astimezone(EASTERN).date() -
            p_time.astimezone(EASTERN).date()).days <= 7:
        return None, 'no verified prior daily close'
    close, _, vol, _ = ordered[-1]
    volume_avg = sum(v[2] for v in ordered[-6:-1]) / 5
    rvol = vol / volume_avg
    vwap = sum(v[2]*v[3] for v in ordered)/sum(v[2] for v in ordered)
    gap = close / p_close - 1
    trigger = max(v[1] for v in ordered[-4:-1])
    dollar_volume = sum(v[2]*v[3] for v in ordered[-6:])
    if not (.01 <= gap <= .10 and rvol >= 1.5 and close > max(vwap, trigger)
            and dollar_volume >= 75_000):
        return None, 'gap, volume or breakout confirmation missing'
    return ('call', close, vwap, expected), f'gap {gap:+.1%} | RVOL {rvol:.2f}x'


def evaluate(now, get, clock_now=None, symbols=None, require_premarket=False, watch=None):
    clock_now = clock_now or (lambda: now)
    symbols = symbols if symbols is not None else watchlist(os.getenv('WATCHLIST', DEFAULT))
    clock = get(CLOCK)
    header = f"HUSTLEWATCH | ROBINHOOD STOCKS | {now.astimezone(PT):%a %b %d %I:%M %p PT}"
    market_open = clock.get('is_open')
    if market_open is False:
        next_open = date(clock.get('next_open'))
        text = next_open.astimezone(PT).strftime('%a %I:%M %p PT') if next_open else 'not verified'
        if not next_open:
            raise ScannerError('Alpaca next regular open unavailable')
        session_open = next_open
        start = next_open.astimezone(EASTERN).replace(hour=8, minute=0, second=0, microsecond=0)
        if not start <= now < session_open:
            return f'{header}\nNO STOCK BUY | Using historical stock watch; next regular open {text}.'
        end = session_open
        premarket = True
    elif market_open is True:
        if require_premarket:
            return f'{header}\nNO STOCK BUY | Opening window passed; using the stock watch.'
        close = date(clock.get('next_close'))
        if not close:
            raise ScannerError('Alpaca session close unavailable')
        start = close.astimezone(EASTERN).replace(hour=9, minute=30, second=0, microsecond=0)
        end = close - 3 * BAR
        premarket = False
        if not start + 21 * BAR <= now < end:
            return f'{header}\nNO BUY | Need 21 completed 5-min bars; no alerts in the final 15 minutes.'
    else:
        raise ScannerError('Alpaca session status unavailable')

    universe = list(dict.fromkeys(symbols + [BASELINE]))
    feeds = ('sip', 'iex') if premarket else ('iex',)
    for feed in feeds:
        try:
            q_params = {'symbols': ','.join(universe), 'feed': feed}
            bars = get_bars(get, universe, start, now, feed)
            snaps = get(DATA + '/v2/stocks/snapshots', q_params)
            checked = clock_now()
            if premarket and feed == 'sip' and not any(quote(snaps.get(s, {}), checked, start)
                                                       for s in universe):
                continue
            break
        except ScannerError:
            if feed == feeds[-1]:
                raise
    session_open = start
    blockers = Counter()
    shortlist = []
    base_rows = [row for row in bars.get(BASELINE, []) if date(row.get('t'))]
    base_q = quote(snaps.get(BASELINE, {}), checked, session_open)
    completed_start = session_open + ((now - session_open) // BAR - 1) * BAR
    base_prices = [(number(row.get('vw')), number(row.get('v'))) for row in base_rows]
    complete_benchmark = (len(base_rows) == (completed_start - session_open) // BAR + 1
               and sorted(date(row['t']) for row in base_rows)
               == [session_open + i * BAR for i in range(len(base_rows))])
    if premarket:
        stamps = [date(row['t']) for row in base_rows]
        complete_benchmark = (len(stamps) >= 6 and len(stamps) == len(set(stamps))
                             and all(start <= t <= completed_start for t in stamps)
                             and all(completed_start - i * BAR in stamps for i in range(3)))
    base_ok = (base_q and complete_benchmark and base_prices
               and all(v and p for p, v in base_prices)
               and base_q[0] > sum(p * v for p, v in base_prices) / sum(v for _, v in base_prices))
    for symbol in symbols:
        q = quote(snaps.get(symbol, {}), checked, session_open)
        if not q:
            blockers[f'no fresh uncrossed {feed.upper()} quote'] += 1
            continue
        momentum, metrics = (premarket_setup(bars.get(symbol, []), snaps.get(symbol, {}), now, start)
                             if premarket else signal(bars.get(symbol, []), now, start))
        if not momentum or momentum[0] != 'call':
            blockers['no fresh bullish volume/trend setup'] += 1
            continue
        levels = setup_levels(q, momentum)
        if not levels:
            blockers['spread, price drift or stop too wide'] += 1
            continue
        shortlist.append((symbol, momentum, metrics, levels, q))
    shortlist.sort(key=lambda x: ((x[4][1]-x[4][0])/x[4][1], x[0]))
    picks, unavailable = [], []
    verified_watch = []
    reasons = [f'{v} {k}' for k, v in blockers.most_common()]
    if not base_ok:
        reasons.append('SPY above-VWAP check not confirmed')
    if len(shortlist) > 8:
        reasons.append(f'{len(shortlist)-8} setups below catalyst-review cutoff')
    if shortlist and base_ok:
        try:
            articles = read_news(get, [s[0] for s in shortlist[:8]], now)
            issuers = get_sec_map(get)
            verified = []
            for name, momentum, metrics, _, _ in shortlist[:8]:
                favorable, adverse = news_evidence(articles, name, now)
                if adverse or not favorable:
                    reasons.append(f'{name}: conflicting or missing catalyst')
                    continue
                pub, kind, headline, link = favorable[0]
                official = sec_evidence(get, issuers.get(name), kind, pub, now)
                if not official:
                    reasons.append(f'{name}: no matching SEC filing')
                    continue
                verified.append((name, momentum, metrics, headline, link, official))
            if verified:
                live = get(DATA + '/v2/stocks/snapshots',
                           {'symbols': ','.join([BASELINE] + [s[0] for s in verified]), 'feed': feed})
                final = clock_now()
                final_base = quote(live.get(BASELINE, {}), final, session_open)
                if (not final_base or final_base[0] <= sum(p*v for p,v in base_prices)/sum(v for _,v in base_prices)
                        or final >= end):
                    reasons.append('SPY or session check failed on re-quote')
                    verified = []
                for name, momentum, metrics, headline, link, official in verified:
                    q = quote(live.get(name, {}), final, session_open)
                    if not q or final >= momentum[3] + 2 * BAR:
                        reasons.append(f'{name}: signal or quote aged out')
                        continue
                    levels = setup_levels(q, momentum)
                    if not levels:
                        reasons.append(f'{name}: moved on re-quote')
                        continue
                    ceiling, stop, target = levels
                    floor = math.ceil(momentum[1] * .998 * CENT) / CENT
                    picks.append(f'{name} | BUY only if live ask is ${floor:.2f}–${ceiling:.2f}\n'
                                 f'{feed.upper()} ask ${q[1]:.2f} at {final.astimezone(PT):%I:%M:%S %p PT} | '
                                 f'invalidate ${stop:.2f} | 2R reference ${target:.2f} | {metrics}\n'
                                 f'{headline}\n{link}\nSEC corroboration: {official}\n'
                                 f'https://robinhood.com/stocks/{name}/')
                    verified_watch.append((name, ceiling, min(date(live[name]['latestQuote']['t']) + FRESH, momentum[3] + 2 * BAR)))
                    if len(picks) == MAX_ALERTS:
                        break
        except (ScannerError, requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
            unavailable.append('required news, SEC or re-quote data unavailable')
            picks.clear()
    body = [header, f'{"PREMARKET" if premarket else "REGULAR SESSION"} | {feed.upper()} | '
            f'{len(symbols)} stocks screened | {len(shortlist)} technical setups']
    if premarket and clock_now() >= end:
        picks.clear()
        unavailable.append('opening bell passed before verification finished')
    if picks:
        if watch is not None:
            watch.extend(verified_watch)
        body.extend(picks)
        body.append('Signal only. Check Robinhood’s current quote and availability yourself. Skip if price moved; no fills guaranteed.')
    else:
        body.append('NO BUY | ' + ('; '.join(unavailable) if unavailable else 'No setup passed every check.'))
        if reasons:
            body.append('What blocked it: ' + '; '.join(reasons[:10]))
    return '\n\n'.join(body)


def scheduled_message(stock, watch):
    if watch:
        ticker, ceiling, _ = watch[0]
        return f'WATCH {ticker} under ${ceiling:.2f} | Volume and trend confirmed'
    text = stock.lower()
    if 'opening bell passed' in text or 'opening window passed' in text:
        reason = 'Opening window passed'
    elif 'historical stock watch' in text:
        reason = 'No regular session today'
    elif 'quote expired before delivery' in text:
        reason = 'Quote expired before delivery'
    elif 'unavailable' in text:
        reason = 'Required market data unavailable'
    elif 'no fresh uncrossed' in text:
        reason = 'Fresh quotes did not support a setup'
    else:
        reason = 'No setup cleared all checks'
    return f'PASS | {reason}'


def main():
    dry = os.getenv('DRY_RUN') == '1'
    scheduled = os.getenv('SCHEDULED_PREMARKET') == '1'
    if scheduled:
        local = datetime.now(PT)
        wait = (next_window(local, 24).replace(second=10) - local).total_seconds()
        if 0 < wait <= 180:
            sleep(wait)
    started, now = monotonic(), datetime.now(timezone.utc)

    def get(url, params=None):
        h = {'User-Agent': 'HustleWatch Research scanner (public repo: github.com/kolinjakob1/market-watch-ai)'}
        if url.startswith((DATA + '/', CLOCK)):
            h = {'APCA-API-KEY-ID': required_env('ALPACA_API_KEY'),
                 'APCA-API-SECRET-KEY': required_env('ALPACA_SECRET_KEY')}
        if scheduled:
            # Do not burn the pre-bell window on retries, redirects or rate limiting.
            wall = datetime.now(PT)
            deadline = next_window(wall, 25)
            # A queued runner that starts after target may still report before the bell.
            if now.astimezone(PT) >= deadline:
                deadline = next_window(wall, 30)
            remaining = (deadline - wall).total_seconds()
            if remaining <= 0.25:
                raise ScannerError('Premarket data deadline reached')
            response = requests.get(url, headers=h, params=params or {}, allow_redirects=False,
                                    timeout=min(4, remaining / 2))
            if response.status_code != 200:
                raise ScannerError(f'Premarket input returned HTTP {response.status_code}')
            payload = response.json()
        else:
            payload = request_json(requests.get, url, 'SEC filings' if not h.get('APCA-API-KEY-ID') else 'Alpaca',
                                   headers=h, params=params or {})
        if not isinstance(payload, dict):
            raise ScannerError('Unexpected upstream data')
        return payload

    def clock_now():
        return now + timedelta(seconds=monotonic() - started)

    def section(fn, change):
        try:
            return fn()
        except (ScannerError, requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
            print(f'{change}: {type(exc).__name__}', file=sys.stderr)
            return change

    symbols = watchlist(os.getenv('WATCHLIST', DEFAULT))
    watch = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        stock_future = pool.submit(section, lambda: evaluate(now, get, clock_now, symbols,
                                          require_premarket=scheduled, watch=watch),
                                   'NO STOCK BUY | A required stock feed was unavailable.')
        crypto_future = pool.submit(section, lambda: crypto_report(now, get, clock_now),
                                    'NO CRYPTO BUY | Crypto prices or bars unavailable.')
        context_future = pool.submit(section, lambda: latest_stock_watch(now, get, symbols),
                                     'STOCK WATCH | Historical prices unavailable.')
        stock = stock_future.result()
        crypto = crypto_future.result()
        context = context_future.result()
    if scheduled:
        local = datetime.now(PT)
        wait = (next_window(local, 25) - local).total_seconds()
        if 0 < wait <= 90:
            sleep(wait)
    local = datetime.now(PT)
    if scheduled and local >= next_window(local, 30) and watch:
        watch.clear()
        stock += '\n\nPASS | Opening bell passed before delivery.'
    if scheduled and watch:
        watch[:] = [candidate for candidate in watch if local < candidate[2]]
        if not watch:
            stock += '\n\nPASS | Quote expired before delivery.'
    message = scheduled_message(stock, watch) if scheduled or dry else None
    if ' | BUY only ' not in stock:
        stock += '\n\n' + context
    report = ('HUSTLEWATCH | STOCKS + CRYPTO\n\n' + stock + '\n\n' + crypto +
              '\n\nReview the live quote and availability in Robinhood. No paper fills or broker orders.')
    print(report)
    if message:
        print(f'Scheduled alert: {message}')
    if not dry:
        send_telegram(telegram_token(required_env('TELEGRAM_BOT_TOKEN')), required_env('TELEGRAM_CHAT_ID'), message if scheduled else report)
        print('Telegram accepted stock report')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'Scanner failed: {type(exc).__name__}', file=sys.stderr)
        sys.exit(1)
