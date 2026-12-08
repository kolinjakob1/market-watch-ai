"""Read-only reference scan for stocks outside entry windows and live spot crypto."""
from datetime import timedelta
import math

from news_scanner import classify
from paper_engine import BAR, EASTERN, date, number
from scanner import ScannerError

DATA = 'https://data.alpaca.markets'
CRYPTO = DATA + '/v1beta3/crypto/us'
COINBASE = 'https://api.exchange.coinbase.com/products'
PAIRS = ('BTC/USD','ETH/USD','SOL/USD','LINK/USD','AVAX/USD','DOGE/USD')
FEED_ERRORS = (ScannerError, ValueError, TypeError, KeyError, AttributeError)


def latest_stock_watch(now, get, symbols):
    """Rank last completed close-to-close moves when there is no cash-session entry."""
    if not symbols:
        return 'STOCK WATCH | No configured stocks.'
    data = get(DATA + '/v2/stocks/bars',
               {'symbols':','.join(symbols), 'feed':'iex', 'timeframe':'1Day',
                'start':(now-timedelta(days=9)).isoformat(), 'limit':1000})
    if data.get('next_page_token') or not isinstance(data.get('bars'),dict):
        raise ScannerError('Incomplete historical stock coverage')
    latest = []
    t_et = now.astimezone(EASTERN)
    for s in symbols:
        distinct = {}
        for row in data['bars'].get(s, []):
            ts, c, vol = (date(row.get('t')), number(row.get('c')), number(row.get('v')))
            if not ts or not c or not vol:
                continue
            day = ts.astimezone(EASTERN).date()
            # For same-day bars, wait until all IEX after-hours activity is done.
            if day > t_et.date() or (day == t_et.date() and t_et.hour < 17):
                continue
            if ts in distinct:
                raise ScannerError('Duplicate daily stock bar')
            distinct[ts] = (c, vol)
        dates = sorted(distinct)
        if len(dates) < 2 or now-dates[-1] > timedelta(days=7):
            continue
        c, vol = distinct[dates[-1]]
        p, _ = distinct[dates[-2]]
        latest.append((s,c,c/p-1,vol,dates[-1]))
    latest.sort(key=lambda row: (-row[2], -row[3], row[0]))
    body = [f'STOCK WATCH | Historical IEX daily data, not executable | {len(latest)}/{len(symbols)} covered']
    if not latest:
        return '\n'.join(body + ['No two recent completed daily bars to rank.'])
    top = latest[:3]
    context = {}
    try:
        news = get(DATA + '/v1beta1/news',
                   {'symbols':','.join(r[0] for r in top),
                    'start':(now-timedelta(hours=30)).isoformat(),
                    'limit':30,'sort':'desc','include_content':'false'})
        if not isinstance(news.get('news'), list):
            raise ScannerError('No vetted stock headlines')
        for a in news['news']:
            if not isinstance(a, dict):
                continue
            t = date(a.get('created_at'))
            if not t or not timedelta(0) <= now-t <= timedelta(hours=30):
                continue
            if not isinstance(a.get('symbols'),list) or len(a['symbols']) != 1:
                continue
            name = a['symbols'][0]
            headline = ' '.join(str(a.get('headline','')).split())[:95]
            if headline and classify(headline) and name not in context:
                context[name] = headline
    except FEED_ERRORS:
        body.append('News unavailable; rankings below use historical prices only.')
    for s,c,m,v,d in top:
        tag = ' | ' + context[s] if s in context else ''
        body.append(f'{s} {m:+.1%} | ${c:.2f} last daily close ({d.astimezone(EASTERN):%b %d}){tag}')
    return '\n'.join(body)


def crypto_price(q, now):
    t, bid, ask = date(q.get('t')), number(q.get('bp')), number(q.get('ap'))
    if not t or not bid or not ask or not timedelta(seconds=-2) <= now-t <= timedelta(seconds=60):
        return None
    if not 0 < bid < ask or (ask-bid)/ask > .003:
        return None
    return bid, ask


def crypto_breakout(rows, now):
    end = now.replace(minute=now.minute//5*5, second=0, microsecond=0)-BAR
    bars = {}
    for row in rows:
        t = date(row.get('t'))
        if not t or not end-20*BAR <= t <= end:
            continue
        vals = tuple(number(row.get(k)) for k in ('c','h','l','v'))
        if not all(vals) or t in bars:
            return None
        bars[t] = vals
    if any(end-i*BAR not in bars for i in range(21)):
        return None
    rows = [bars[end-i*BAR] for i in range(20,-1,-1)]
    close, _, _, vol = rows[-1]
    level = max(v[1] for v in rows[-13:-1])
    lo = min(v[2] for v in rows[-4:-1])
    rvol = vol / (sum(v[3] for v in rows[:-1])/20)
    if close <= level or rvol < 1.7 or close < sum(v[0] for v in rows[-10:])/10:
        return None
    return end, close, level, lo, rvol


def crypto_report(now, get, clock_now):
    opts = {'symbols':','.join(PAIRS)}
    bars = get(CRYPTO+'/bars', dict(opts, timeframe='5Min', limit=1000,
                                   start=(now-timedelta(hours=3)).isoformat(),
                                   end=(now-BAR).isoformat()))
    if bars.get('next_page_token') or not isinstance(bars.get('bars'),dict):
        raise ScannerError('Incomplete crypto bars')
    quotes = get(CRYPTO+'/latest/quotes',opts).get('quotes',{})
    checked = clock_now()
    liquid = {s:q for s in PAIRS if (q:=crypto_price(quotes.get(s,{}) or {},checked))}
    rows = []
    for s, q in liquid.items():
        if (x:=crypto_breakout(bars['bars'].get(s,[]),now)):
            rows.append((s,x))
    rows.sort(key=lambda row:-row[1][-1])
    result = [f'CRYPTO SPOT | {len(liquid)}/{len(PAIRS)} fresh Alpaca quotes | {len(rows)} breakout setups']
    accepted, skipped = 0, 0
    for s,(stamp,close,level,low,rvol) in rows[:3]:
        try:
            cb = get(COINBASE+'/'+s.replace('/','-')+'/ticker')
            fresh = get(CRYPTO+'/latest/quotes',{'symbols':s}).get('quotes',{}).get(s,{})
            final = clock_now()
            other = crypto_price({'t':cb.get('time'),'bp':cb.get('bid'),'ap':cb.get('ask')},final)
            home = crypto_price(fresh, final)
            if not home or not other or final >= stamp + 2 * BAR:
                skipped += 1
                continue
            a, b = sum(home)/2, sum(other)/2
            ask_ceiling = close*1.002
            stop = min(level,low)*.999
            risk = (ask_ceiling-stop)/ask_ceiling
            if abs(a/b-1) > .003 or min(home[0],other[0]) <= level or max(home[1],other[1]) > ask_ceiling or not .004 <= risk <= .02:
                skipped += 1
                continue
            # Prices are displayed conservatively to 4 or 6 decimals for low nominal coins.
            places = 2 if close >= 10 else (4 if close >= 1 else 6)
            scale = 10**places
            ceiling = math.floor(ask_ceiling*scale)/scale
            floor = math.ceil(level*scale)/scale
            if ceiling <= floor or max(home[1],other[1]) > ceiling:
                skipped += 1
                continue
            target = ceiling+2*(ceiling-stop)
            result.append(f'{s} | BUY only within ${floor:.{places}f}–${ceiling:.{places}f} | '
                          f'invalidate ${stop:.{places}f} | 2R ${target:.{places}f} | RVOL {rvol:.1f}x\n'
                          f'{final:%H:%M:%S UTC} | Alpaca ask ${home[1]:.{places}f} | Coinbase ask ${other[1]:.{places}f}')
            accepted += 1
            if accepted == 2:
                break
        except FEED_ERRORS:
            skipped += 1
    if not accepted:
        result.append('NO CRYPTO BUY | ' + ('Price/second-venue check failed.' if skipped else
                                           'No fresh setup cleared volume and spread filters.'))
    if liquid:
        result.append('Observed spot asks: '+', '.join(f'{s} ${q[1]:,.6g}' for s,q in liquid.items()))
    return '\n'.join(result)
