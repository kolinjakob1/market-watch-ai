"""Read-only U.S. stock alerts; never place orders or read/write a paper ledger."""
import math
import os
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from time import monotonic
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

from news_scanner import classify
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


def get_bars(get, symbols, start, as_of):
    page = get(DATA + '/v2/stocks/bars', {'symbols': ','.join(symbols), 'timeframe': '5Min',
               'feed': 'iex', 'limit': 10000, 'start': start.isoformat(),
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


def evaluate(now, get, clock_now=None, symbols=None):
    clock_now = clock_now or (lambda: now)
    symbols = symbols if symbols is not None else watchlist(os.getenv('WATCHLIST', DEFAULT))
    clock = get(CLOCK)
    header = f"HUSTLEWATCH | ROBINHOOD STOCKS | {now.astimezone(PT):%a %b %d %I:%M %p PT}"
    if clock.get('is_open') is False:
        next_open = date(clock.get('next_open'))
        text = next_open.astimezone(PT).strftime('%a %I:%M %p PT') if next_open else 'not verified'
        return f'{header}\nNO BUY | Market closed. Next regular open: {text}.\nNo paper trades or orders.'
    close = date(clock.get('next_close'))
    if clock.get('is_open') is not True or not close:
        raise ScannerError('Alpaca session status unavailable')
    session_open = close.astimezone(EASTERN).replace(hour=9, minute=30, second=0, microsecond=0)
    if not session_open + 21 * BAR <= now < close - 3 * BAR:
        return f'{header}\nNO BUY | Need 21 completed 5-min bars; no alerts in the final 15 minutes.'

    universe = list(dict.fromkeys(symbols + [BASELINE]))
    bars = get_bars(get, universe, session_open, now)
    q_params = {'symbols': ','.join(universe), 'feed': 'iex'}
    snaps = get(DATA + '/v2/stocks/snapshots', q_params)
    checked = clock_now()
    blockers = Counter()
    shortlist = []
    base_rows = [row for row in bars.get(BASELINE, []) if date(row.get('t'))]
    base_q = quote(snaps.get(BASELINE, {}), checked, session_open)
    completed_start = session_open + ((now - session_open) // BAR - 1) * BAR
    base_prices = [(number(row.get('vw')), number(row.get('v'))) for row in base_rows]
    base_ok = (base_q and len(base_rows) == (completed_start - session_open) // BAR + 1
               and sorted(date(row['t']) for row in base_rows)
               == [session_open + i * BAR for i in range(len(base_rows))]
               and all(v and p for p, v in base_prices)
               and base_q[0] > sum(p * v for p, v in base_prices) / sum(v for _, v in base_prices))
    for symbol in symbols:
        q = quote(snaps.get(symbol, {}), checked, session_open)
        if not q:
            blockers['no fresh uncrossed IEX quote'] += 1
            continue
        momentum, metrics = signal(bars.get(symbol, []), now, session_open)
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
                           {'symbols': ','.join([BASELINE] + [s[0] for s in verified]), 'feed': 'iex'})
                final = clock_now()
                final_base = quote(live.get(BASELINE, {}), final, session_open)
                if (not final_base or final_base[0] <= sum(p*v for p,v in base_prices)/sum(v for _,v in base_prices)
                        or final >= close - 3 * BAR):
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
                                 f'IEX ask ${q[1]:.2f} at {final.astimezone(PT):%I:%M:%S %p PT} | '
                                 f'invalidate ${stop:.2f} | 2R reference ${target:.2f} | {metrics}\n'
                                 f'{headline}\n{link}\nSEC corroboration: {official}\n'
                                 f'https://robinhood.com/stocks/{name}/')
                    if len(picks) == MAX_ALERTS:
                        break
        except (ScannerError, requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
            unavailable.append('required news, SEC or re-quote data unavailable')
            picks.clear()
    body = [header, f'{len(symbols)} stocks screened | {len(shortlist)} technical setups']
    if picks:
        body.extend(picks)
        body.append('Signal only. Check Robinhood’s current quote and availability yourself. Skip if price moved; no fills guaranteed.')
    else:
        body.append('NO BUY | ' + ('; '.join(unavailable) if unavailable else 'No setup passed every check.'))
        if reasons:
            body.append('What blocked it: ' + '; '.join(reasons[:10]))
    return '\n\n'.join(body)


def main():
    dry = os.getenv('DRY_RUN') == '1'
    started, now = monotonic(), datetime.now(timezone.utc)

    def get(url, params=None):
        h = {'User-Agent': 'HustleWatch Research scanner (public repo: github.com/kolinjakob1/market-watch-ai)'}
        if url.startswith((DATA + '/', CLOCK)):
            h = {'APCA-API-KEY-ID': required_env('ALPACA_API_KEY'),
                 'APCA-API-SECRET-KEY': required_env('ALPACA_SECRET_KEY')}
        payload = request_json(requests.get, url, 'SEC filings' if not h.get('APCA-API-KEY-ID') else 'Alpaca',
                               headers=h, params=params or {})
        if not isinstance(payload, dict):
            raise ScannerError('Unexpected upstream data')
        return payload

    try:
        report = evaluate(now, get, lambda: now + timedelta(seconds=monotonic() - started))
    except (ScannerError, requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
        print('Required market data unavailable: ' + type(exc).__name__, file=sys.stderr)
        report = 'HUSTLEWATCH | ROBINHOOD STOCKS\nNO BUY | Required market data unavailable. No paper trades or orders.'
    print(report)
    if not dry:
        send_telegram(telegram_token(required_env('TELEGRAM_BOT_TOKEN')), required_env('TELEGRAM_CHAT_ID'), report)
        print('Telegram accepted stock report')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'Scanner failed: {type(exc).__name__}', file=sys.stderr)
        sys.exit(1)
