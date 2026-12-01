"""Free provider catalog and event checks; does not request odds or send Telegram."""
from collections import Counter
from datetime import datetime, timezone
import json
import requests
import sports_engine as s
from scanner import request_json, required_env, ScannerError

def main():
    now = datetime.now(timezone.utc)
    usage = {}
    auth = {'apiKey':required_env('ODDS_API_KEY')}
    base = 'https://api.the-odds-api.com/v4/sports'
    catalog = request_json(requests.get,base,'Odds API',params=auth,usage=usage)
    if not isinstance(catalog,list):
        raise ScannerError('Invalid catalog')
    print('Quota:',s.quota_status(usage,now),'used:',usage.get('x-requests-used'),'remaining:',usage.get('x-requests-remaining'))
    raw = s.discover(now)
    mapping = s.league_mapping(catalog)
    scoped = [(m,*s.classify_market(m,mapping)) for m in raw]
    print('Discovered by exchange league:',json.dumps(Counter(s.market_league(m) for m in raw),sort_keys=True))
    print('Scoped:',json.dumps(Counter(g for m,g,k in scoped if g)))
    chosen,_ = s.choose_leagues(scoped,{i['key'] for i in catalog if i.get('active')},now,0)
    print('Selected feeds:',chosen)
    for key in chosen:
        rows = request_json(requests.get,base+'/'+key+'/events','Odds API',params=auth,usage=usage)
        if not isinstance(rows,list):
            raise ScannerError('Invalid event feed')
        markets = [m for m,g,k in scoped if k==key]
        matched = [m for m in markets if s.match(m,rows)]
        print(f'{key}: {len(rows)} reference events, {len(markets)} contracts, {len(matched)} exact matches')
        print('Example exchange teams:',[[side.get('team',{}).get('name') for side in m.get('marketSides',[])] for m in markets[:4]])
        print('Example reference teams:',[[e.get('home_team'),e.get('away_team')] for e in rows[:4]])
    print('Final quota:',s.quota_status(usage,now),'used:',usage.get('x-requests-used'),'remaining:',usage.get('x-requests-remaining'))
if __name__ == '__main__':
    main()
