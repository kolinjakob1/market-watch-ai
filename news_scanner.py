"""Source-linked stock/crypto news alerts. No orders or trade signals."""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from scanner import ScannerError, request_json, required_env, send_telegram, telegram_token

API = 'https://data.alpaca.markets/v1beta1/news'
STATE = Path(__file__).with_name('news_state.json')


def stamp(value):
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result if result.tzinfo else None
    except (ValueError, AttributeError, TypeError):
        return None


def load(path):
    if not path.exists():
        return {'version': 1, 'seen': {}}
    state = json.loads(path.read_text())
    if (state.get('version') != 1 or not isinstance(state.get('seen'), dict)
            or not all(isinstance(k, str) and stamp(v) for k, v in state['seen'].items())):
        raise ScannerError('Invalid news ledger; refusing to reset')
    return state


def save(path, state):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + '\n')
    tmp.replace(path)


def fetch(now):
    headers = {'APCA-API-KEY-ID': required_env('ALPACA_API_KEY'),
               'APCA-API-SECRET-KEY': required_env('ALPACA_SECRET_KEY')}
    params = {'start': (now - timedelta(hours=2)).isoformat(),
              'sort': 'asc', 'limit': 50, 'include_content': 'false'}
    # Omit end: Alpaca chooses the latest time permitted by the account's feed.
    # Empty symbols means broad feed, including market-wide news.
    if os.getenv('NEWS_SYMBOLS', '').strip():
        params['symbols'] = os.environ['NEWS_SYMBOLS'].strip().upper()
    articles = []
    tokens = set()
    for _ in range(20):
        data = request_json(requests.get, API, 'Alpaca news', headers=headers, params=params.copy())
        if not isinstance(data, dict) or not isinstance(data.get('news'), list):
            raise ScannerError('Unexpected Alpaca news response')
        articles.extend(data['news'])
        token = data.get('next_page_token')
        if not token:
            return articles
        if not isinstance(token, str) or token in tokens:
            raise ScannerError('Repeated/invalid news pagination token')
        tokens.add(token)
        params['page_token'] = token
    raise ScannerError('News pagination incomplete; refusing to claim full coverage')


def symbol_key(value):
    return str(value).upper().strip().replace('/', '')


def asset_universe():
    """Use active Alpaca paper assets, not ticker spelling as listing evidence."""
    headers = {'APCA-API-KEY-ID': required_env('ALPACA_API_KEY'),
               'APCA-API-SECRET-KEY': required_env('ALPACA_SECRET_KEY')}
    equities, crypto = set(), set()
    for kind, result in [('us_equity', equities), ('crypto', crypto)]:
        rows = request_json(requests.get, 'https://paper-api.alpaca.markets/v2/assets',
                            'Alpaca assets', headers=headers,
                            params={'status':'active', 'asset_class':kind})
        if not isinstance(rows, list) or not rows:
            raise ScannerError('Unavailable Alpaca asset universe')
        for asset in rows:
            if not isinstance(asset, dict) or not asset.get('tradable') or asset.get('status') != 'active':
                continue
            if kind == 'us_equity' and asset.get('exchange') not in {'NASDAQ','NYSE','AMEX','ARCA','BATS','NYSEARCA','NYSEAMERICAN'}:
                continue
            symbol = symbol_key(asset.get('symbol',''))
            if symbol:
                result.add(symbol)
                if kind == 'crypto' and symbol.endswith('USD'):
                    result.add(symbol[:-3])
    if not equities or not crypto:
        raise ScannerError('Incomplete Alpaca asset universe')
    return equities, crypto


# Headline-only heuristics: uncertainty/negation wins over directional language.
RULES = [
    (r'\b(?:fda|regulator)\b.{0,70}\b(?:rejects?|rejected|denies|denied|complete response letter)\b|\bcomplete response letter\b',
     'FDA setback', 'Potentially bearish', 'Regulatory rejection may delay or reduce future sales.', 'Read the regulator or issuer statement and check whether resubmission is possible.'),
    (r'\bprofit warning\b|\b(?:cuts?|lowers?|slashes?)\b.{0,35}\b(?:guidance|outlook|forecast)\b',
     'Profit warning / guidance cut', 'Potentially bearish', 'Management expects weaker performance.', 'Compare the new guidance with prior guidance and analyst expectations.'),
    (r'\b(?:registered direct offering|public offering|stock offering|share offering|dilutive offering|equity financing)\b',
     'Share offering', 'Potentially bearish', 'New shares may dilute existing shareholders.', 'Check offering price, share count, warrants and cash runway.'),
    (r'\breverse (?:stock |share )?split\b',
     'Reverse split', 'Uncertain / caution', 'A reverse split changes share count and nominal price, not business value by itself.', 'Check split terms, liquidity and any listing-compliance notice.'),
    (r'\bstrategic review\b|\bstrategic alternatives\b',
     'Strategic review', 'Uncertain', 'Management may be considering restructuring or a sale; no deal is assured.', 'Look for a confirmed agreement or issuer announcement.'),
    (r'\b(?:clinical trial|phase [123]|topline|top-line)\b',
     'Clinical trial results', 'Uncertain', 'Clinical data may alter prospects for a drug.', 'Read primary endpoints, safety findings and trial size; a trial result is not FDA approval.'),
    (r'\b(?:fda|food and drug administration)\b.{0,60}\b(?:approves|approved|grants approval)\b|\b(?:receives|wins|secures|granted)\b.{0,45}\bfda approval\b',
     'FDA approval', 'Potentially bullish', 'Approval may allow commercialization and future revenue.', 'Verify the exact approval and indication; check commercial potential and cash needs.'),
    (r'\b(?:wins?|awarded|secures?|lands?)\b.{0,65}\b(?:contract|order|award)\b|\bcontract award\b',
     'Contract award', 'Potentially bullish', 'New business may increase future revenue.', 'Verify contract value, duration, binding terms and materiality relative to revenue.'),
    (r'\b(?:beats?|tops?|exceeds?)\b.{0,45}\b(?:estimates|expectations|consensus)\b',
     'Earnings / estimates beat', 'Potentially bullish', 'Results exceeded a reported benchmark.', 'Check revenue, earnings, forward guidance and what the market expected.'),
    (r'\b(?:misses?|falls short of)\b.{0,45}\b(?:estimates|expectations|consensus)\b',
     'Earnings / estimates miss', 'Potentially bearish', 'Results fell short of a reported benchmark.', 'Check the benchmark, guidance and whether the miss is already priced in.'),
    (r'\b(?:merger|acquisition|acquires?|takeover|buyout)\b',
     'Merger / acquisition', 'Uncertain', 'Deal terms affect buyer and target differently.', 'Identify the buyer and target, offer price, financing and closing conditions.'),
    (r'\b(?:earnings|quarterly results|financial results|guidance)\b',
     'Earnings / guidance', 'Uncertain', 'Reported financial results can change expectations.', 'Compare results and guidance with consensus; verify the original release.'),
    (r'\b(?:bitcoin|ethereum|crypto(?:currency)?|blockchain|stablecoin)\b.{0,90}\b(?:etf|regulation|approval|hack|upgrade|ban|inflows|outflows|adoption|lawsuit)\b|\b(?:etf|regulation|approval|hack|upgrade|ban|inflows|outflows|adoption|lawsuit)\b.{0,90}\b(?:bitcoin|ethereum|crypto(?:currency)?|stablecoin)\b',
     'Crypto catalyst', 'Uncertain', 'Regulatory, security or adoption news may affect demand or risk.', 'Verify the original announcement, affected asset and market response.'),
]


def classify(headline):
    text = headline.lower()
    hits = [rule for rule in RULES if re.search(rule[0], text)]
    if not hits:
        return None
    _, category, impact, why, check = hits[0]
    if (re.search(r'\b(?:may|might|could|rumou?rs?|unconfirmed|not|denies|denied|expects?|seeks?|awaits?|pending|proposed|anticipated|potential)\b', text)
            and impact != 'Uncertain / caution' and category != 'FDA setback'):
        impact = 'Uncertain'
    if len({rule[2] for rule in hits if rule[2].startswith('Potentially')}) > 1:
        impact = 'Uncertain'
    return category, impact, why, check


def select(articles, state, now, universe=None):
    pending = {}
    for article in articles:
        if not isinstance(article, dict):
            raise ScannerError('Invalid news article')
        published = stamp(article.get('created_at'))
        updated = stamp(article.get('updated_at')) or published
        identity = article.get('id')
        if not published or not updated or identity is None:
            raise ScannerError('News article missing identity/timestamp')
        age = (now - updated).total_seconds()
        if not -60 <= age <= 3600 or published > now + timedelta(seconds=60):
            continue
        key = f'{identity}:{updated.isoformat()}'
        if key in state['seen']:
            continue
        url = article.get('url', '')
        if not isinstance(url, str):
            raise ScannerError('Invalid news source link')
        parsed = urlparse(url)
        if parsed.scheme not in ('https', 'http') or not parsed.netloc or parsed.username:
            raise ScannerError('Missing/unsafe news source link')
        headline = ' '.join(str(article.get('headline', '')).split())
        if not headline:
            raise ScannerError('Missing news headline')
        symbols = article.get('symbols') or []
        if not isinstance(symbols, list):
            raise ScannerError('Invalid news symbols')
        catalyst = classify(headline)
        if not catalyst:
            continue
        category, impact, why, check = catalyst
        if universe is not None:
            equities, crypto = universe
            matched = [s for s in symbols if symbol_key(s) in equities or
                       (category == 'Crypto catalyst' and symbol_key(s) in crypto)]
            if not matched:
                continue
            symbols = matched
        message = ('HUSTLEWATCH | NEWS RESEARCH, NOT A TRADE SIGNAL\n'
                   + headline[:240] + '\n'
                   + 'Symbols: ' + ', '.join(str(s)[:20] for s in symbols[:12]) + '\n'
                   + 'Catalyst: ' + category + '\n'
                   + 'Typical impact: ' + impact + ' (headline only)\n'
                   + 'Why it matters: ' + why + '\n'
                   + 'Verify: ' + check + '\n'
                   + 'Source: ' + str(article.get('source', 'Alpaca feed'))[:60] + '\n'
                   + 'Published: ' + published.astimezone(ZoneInfo('America/Los_Angeles')).strftime('%b %d %I:%M %p %Z') + '\n'
                   + ('Updated: ' + updated.astimezone(ZoneInfo('America/Los_Angeles')).strftime('%b %d %I:%M %p %Z') + '\n' if updated != published else '')
                   + f'Published {max(0, int((now-published).total_seconds()/60))} min ago; feed may be delayed 15 min.\n'
                   + url[:1800] + '\nCheck original source and current price, volume and spread. No entry recommendation.')
        pending[key] = (updated, message)
    return sorted(pending.items(), key=lambda pair: pair[1][0])


def run(now, path=STATE, dry_run=False):
    state = load(path)
    pending = select(fetch(now), state, now, asset_universe())
    # Oldest first; excess eligible stories remain unseen for the next run.
    batch = pending[:10]
    token = telegram_token(required_env('TELEGRAM_BOT_TOKEN')) if batch and not dry_run else None
    chat = required_env('TELEGRAM_CHAT_ID') if batch and not dry_run else None
    for key, (_, message) in batch:
        if dry_run:
            print(message)
        else:
            send_telegram(token, chat, message)
            # A failed send is retried next scan; only accepted messages are marked.
            # A crash after send but before save can repeat one alert (at least once).
            state['seen'][key] = now.isoformat()
            save(path, state)
    if not dry_run:
        state['seen'] = {key: value for key, value in state['seen'].items()
                         if now - stamp(value) < timedelta(hours=48)}
        state['last_scan'] = {'time': now.isoformat(), 'sent': len(batch),
                              'pending': len(pending) - len(batch)}
        save(path, state)
    print(f'News: eligible={len(pending)} {"previewed" if dry_run else "accepted"}={len(batch)}; '
          f'pending={len(pending)-len(batch)}; provider coverage/latency not guaranteed')


if __name__ == '__main__':
    try:
        run(datetime.now(timezone.utc), dry_run='--dry-run' in sys.argv)
    except (ScannerError, ValueError, OSError) as exc:
        print(f'News scan failed: {type(exc).__name__}: {str(exc)[:160]}', file=sys.stderr)
        sys.exit(1)
