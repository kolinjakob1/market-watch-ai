import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, Mock
from test_scanner import NOW, event, market
import scanner
import sports_engine as sports
import crypto_scanner as crypto

class Repairs(unittest.TestCase):
    def test_live_and_upcoming_discovered_finished_window_excluded(self):
        rows=[]
        for hours in [-2, 2, -12, 60]:
            m=market();m.update(id=str(hours), gameStartTime=(NOW+timedelta(hours=hours)).isoformat(),
                               marketType='moneyline',active=True,status='MARKET_STATUS_OPEN')
            rows.append(m)
        with patch.object(sports,'request_json',return_value={'markets':rows}):
            self.assertEqual({m['id'] for m in sports.discover(NOW)},{'-2','2'})
    def test_rejection_diagnostics_distinguish_consensus_and_quote_failures(self):
        bbo={'state':'MARKET_STATE_OPEN','bestBid':{'value':'.49','currency':'USD'},
             'bestAsk':{'value':'.50','currency':'USD'}}
        e=event();e['bookmakers']=e['bookmakers'][:2]
        diagnostics={}
        self.assertEqual(sports.evaluate(market(),bbo,e,NOW,diagnostics=diagnostics),[])
        self.assertEqual(diagnostics,{'unverified book consensus':1})
        bbo['bestAsk']['value']='.80'
        sports.evaluate(market(),bbo,event(),NOW,diagnostics=diagnostics)
        self.assertEqual(diagnostics['invalid or wide exchange quote'],1)

    def test_live_needs_fresh_book_and_exchange_samples(self):
        e=event();e['commence_time']=(NOW-timedelta(hours=1)).isoformat()
        bbo={'state':'MARKET_STATE_OPEN','bestBid':{'value':'.49','currency':'USD'},
             'bestAsk':{'value':'.50','currency':'USD'},'lastPriceSample':{'ts':NOW.isoformat()}}
        self.assertTrue(sports.evaluate(market(),bbo,e,NOW))
        bbo['lastPriceSample']['ts']=(NOW-timedelta(seconds=31)).isoformat()
        self.assertEqual(sports.evaluate(market(),bbo,e,NOW),[])
        for book in e['bookmakers']:book['last_update']=(NOW-timedelta(seconds=61)).isoformat()
        self.assertIsNone(sports.consensus(e,NOW))
    def test_telegram_preserves_full_long_report(self):
        message='candidate\n'*1000
        with patch.object(scanner,'request_json',return_value={'ok':True}) as req:
            scanner.send_telegram('123:abc','123',message)
            chunks=[c.kwargs['json']['text'] for c in req.call_args_list]
            self.assertEqual(''.join(chunks),message)
            self.assertTrue(all(len(c)<=3900 for c in chunks))
    def test_crypto_entry_exit_fees_and_cooldown(self):
        state={'cash':500.,'positions':{},'closed':[],'cooldown':{}}
        q={'BTC/USD':{'t':NOW.isoformat(),'bp':100.,'ap':100.1}}
        candidate={'stop':98.,'target':104.,'rsi':60.,'volume_multiple':2.,'bar':NOW.isoformat()}
        with patch.object(crypto,'SCAN_TIME',NOW),patch.object(crypto,'SYMBOLS',['BTC/USD']),patch.object(crypto,'setup',return_value=candidate):
            notes=crypto.process(state,{'BTC/USD':[]},q)
            self.assertEqual(len(state['positions']),1)
            self.assertIn('PAPER BUY',notes[0])
            self.assertGreaterEqual(state['cash'],375)
            q['BTC/USD']['bp']=105.;q['BTC/USD']['ap']=105.1
            crypto.process(state,{'BTC/USD':[]},q)
            self.assertFalse(state['positions'])
            self.assertGreater(state['cash'],500)
            self.assertEqual(len(state['closed']),1)
            self.assertIn('BTC/USD',state['cooldown'])
    def test_crypto_nonfinite_and_stale_quote_blocked(self):
        with patch.object(crypto,'SCAN_TIME',NOW):
            for ask in [float('nan'),float('inf')]:
                self.assertIsNone(crypto.quote_prices({'t':NOW.isoformat(),'bp':100,'ap':ask}))
            self.assertIsNone(crypto.quote_prices({'t':(NOW-timedelta(hours=1)).isoformat(),'bp':100,'ap':100.1}))

class SportsReportTests(unittest.TestCase):
    def test_college_school_nickname_and_abbreviation_matching(self):
        m = market()
        for side,name in zip(m['marketSides'],('USC','Washington')):
            side['team'].update(name=name,league='cbb')
        e = event()
        e.update(home_team='USC Trojans',away_team='Washington Huskies')
        self.assertIsNotNone(sports.match(m,[e]))
        self.assertEqual(sports.event_team(m['marketSides'][0],e),'usctrojans')
        e['away_team']='Washington State Cougars'
        self.assertIsNone(sports.match(m,[e]))
        m['marketSides'][1]['team']['name']='Miami'
        e['away_team']='Miami Hurricanes'
        self.assertIsNone(sports.match(m,[e]))

    def test_explicit_full_name_alias_not_fuzzy(self):
        m = market()
        m['marketSides'][0]['team'].update(name='Celtics',alias='Boston Celtics')
        self.assertIsNotNone(sports.match(m,[event()]))
        m['marketSides'][0]['team']['alias'] = 'Boston'
        self.assertIsNone(sports.match(m,[event()]))
        m['marketSides'][0]['team']['alias'] = 'Boston Celtics'
        self.assertIsNone(sports.match(m,[event(),event()]))

    def test_quota_status_distinguishes_missing_headers_and_pacing(self):
        self.assertIn('missing', sports.quota_status({}, NOW))
        self.assertIn('exhausted', sports.quota_status({'x-requests-used':500,'x-requests-remaining':0}, NOW))
        self.assertIn('paced', sports.quota_status({'x-requests-used':28,'x-requests-remaining':472}, NOW))
        self.assertEqual(sports.quota_status({'x-requests-used':0,'x-requests-remaining':500}, NOW),'available')

    def test_scope_and_rotation_reserve_three_categories(self):
        catalog = [{'key':'soccer_epl','title':'EPL','active':True},
                   {'key':'soccer_japan_j_league','title':'J League','active':True},
                   {'key':'soccer_uefa_champs_league_women','title':'UWCL','active':True}]
        mapping = sports.league_mapping(catalog)
        scoped = []
        for code in ('nba','ncaab','ncaab_d2','epl','j1','uwcl','nfl','wncaab'):
            m = market()
            for side in m['marketSides']:
                side['team']['league'] = code
            group,key = sports.classify_market(m,mapping)
            if group:
                scoped.append((m,group,key))
        self.assertEqual(len(scoped),6)
        self.assertEqual(scoped[-1][1:], (sports.NFL, 'americanfootball_nfl'))
        self.assertEqual(scoped[2][1:],(sports.COLLEGE,None))
        active = {'basketball_nba','basketball_ncaab','soccer_epl','soccer_japan_j_league'}
        one,cursor = sports.choose_leagues(scoped,active,NOW,0)
        two,_ = sports.choose_leagues(scoped,active,NOW,cursor)
        self.assertEqual(one,['basketball_ncaab','soccer_epl','basketball_nba'])
        self.assertEqual(two,['basketball_ncaab','soccer_japan_j_league','basketball_nba'])
        nfl_first,_ = sports.choose_leagues(scoped, active | {'americanfootball_nfl'}, NOW, 0)
        self.assertEqual(nfl_first,['americanfootball_nfl','basketball_ncaab','soccer_epl','basketball_nba'])

    def test_nfl_exact_identity_and_moneyline(self):
        m, e = market(), event()
        for side, name in zip(m['marketSides'], ('Chiefs', 'LA Rams')):
            side['team'].update(name=name, alias=name, league='nfl')
        e.update(home_team='Kansas City Chiefs', away_team='Los Angeles Rams')
        for b in e['bookmakers']:
            b['markets'][0]['outcomes'][0]['name'] = e['home_team']
            b['markets'][0]['outcomes'][1]['name'] = e['away_team']
        self.assertIs(sports.match(m,[e]),e)
        self.assertEqual(sports.event_team(m['marketSides'][0],e),'kansascitychiefs')
        self.assertEqual(sports.event_team(m['marketSides'][1],e),'losangelesrams')
        bbo = {'state':'MARKET_STATE_OPEN','bestBid':{'value':'.49','currency':'USD'},
               'bestAsk':{'value':'.50','currency':'USD'}}
        self.assertTrue(sports.evaluate(m,bbo,e,NOW))
        m['marketSides'][1]['team'].update(name='Los Angeles',alias='Los Angeles')
        self.assertIsNone(sports.match(m,[e]))
        m['marketSides'][1]['team'].update(name='Rams',alias='Los Angeles Chargers')
        self.assertIsNone(sports.match(m,[e]))

    def test_soccer_draw_is_not_discarded_or_used_as_two_way(self):
        e = event((2.5,3.0))
        for b in e['bookmakers']:
            b['markets'][0]['outcomes'].append({'name':'Draw','price':3.5})
        result = sports.soccer_consensus(e,NOW)
        self.assertIsNotNone(result)
        self.assertAlmostEqual(sum(result[0].values()),1.0)
        self.assertGreater(result[0]['draw'],0)
        self.assertIsNone(sports.consensus(e,NOW))

    def test_credit_budget_fails_closed_and_preserves_monthly_allowance(self):
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.assertEqual(sports.credit_budget({}, start), 0)
        self.assertEqual(sports.credit_budget({'x-requests-used': 0, 'x-requests-remaining': 500}, start), 14)
        self.assertEqual(sports.credit_budget({'x-requests-used': 14, 'x-requests-remaining': 486}, start), 0)
        self.assertEqual(sports.credit_budget({'x-requests-used': 0, 'x-requests-remaining': 500}, start + timedelta(days=30)), 434)
        self.assertEqual(sports.credit_budget({'x-requests-used': 0, 'x-requests-remaining': 1}, start), 1)

    def test_ten_distinct_candidates_and_live_coverage(self):
        markets, events = [], []
        for i in range(14):
            m, e = market(), event()
            start = NOW + timedelta(hours=i+1) if i else NOW-timedelta(minutes=20)
            e['home_team'] += str(i);e['away_team'] += str(i)
            e['commence_time']=start.isoformat()
            for b in e['bookmakers']:
                b['markets'][0]['outcomes'][0]['name']=e['home_team']
                b['markets'][0]['outcomes'][1]['name']=e['away_team']
            m.update(id=str(i),slug='game'+str(i),gameStartTime=start.isoformat())
            for side,team in zip(m['marketSides'],[e['home_team'],e['away_team']]):
                side['team'].update(name=team,league='nba')
            markets.append(m);events.append(e)
        def api(method,url,service,**kwargs):
            if 'usage' in kwargs:
                kwargs['usage'].update({'x-requests-used':0,'x-requests-remaining':500,'x-requests-last':0})
            if url.endswith('/sports'):return [{'key':'basketball_nba','active':True,'title':'NBA'}]
            if url.endswith('/odds'):return events
            return {'marketData':{'state':'MARKET_STATE_OPEN','bestBid':{'value':'.49','currency':'USD'},
                    'bestAsk':{'value':'.50','currency':'USD'},'lastPriceSample':{'ts':NOW.isoformat()}}}
        with tempfile.TemporaryDirectory() as tmp,patch.object(sports,'discover',return_value=markets),patch.object(sports,'request_json',side_effect=api),patch.object(sports,'required_env',return_value='fake'),patch.object(sports,'Path',return_value=Path(tmp)/'sports.json'),patch.object(sports,'datetime',wraps=datetime) as clock:
            # Keep the fixture's book/quote timestamps aligned with the simulated scan clock.
            clock.now.return_value=NOW
            body,delivered=sports.run(NOW)
            self.assertIn('14 assessed basketball',body)
            self.assertIn('Boston Celtics0 ML',body)
            self.assertIn('Model ',body)
            self.assertNotIn('additional exchange listings',body)
            self.assertEqual(body.count('\nBUY | '),10)
            self.assertIn('SPORTS SCAN | 10 BUY',body)
            delivered()
            repeated, _ = sports.run(NOW)
            self.assertIn('14 assessed basketball', repeated)
            self.assertEqual(repeated.count('\nBUY | '), 10)

class CryptoScheduleTests(unittest.TestCase):
    def test_recent_breakout_survives_late_scan_without_chasing(self):
        bars=[]
        for i in range(80):
            close=103. if i>=78 else 100.
            bars.append({'t':(NOW-timedelta(minutes=(80-i)*5)).isoformat(),
                         'c':close,'h':close+.2,'l':close-.2,'v':250 if i==78 else 100})
        with patch.object(crypto,'SCAN_TIME',NOW),patch.object(crypto,'ema',side_effect=[102.,101.]),patch.object(crypto,'rsi',return_value=60.),patch.object(crypto,'atr',return_value=1.):
            setup=crypto.setup(bars,103.,103.05)
            self.assertIsNotNone(setup)
            self.assertEqual(setup['bar'],bars[78]['t'])
        with patch.object(crypto,'SCAN_TIME',NOW),patch.object(crypto,'ema',side_effect=[102.,101.]),patch.object(crypto,'rsi',return_value=60.),patch.object(crypto,'atr',return_value=1.):
            self.assertIsNone(crypto.setup(bars,105.,105.05))
        with patch.object(crypto,'SCAN_TIME',NOW+timedelta(minutes=21)),patch.object(crypto,'ema',side_effect=[102.,101.]),patch.object(crypto,'rsi',return_value=60.),patch.object(crypto,'atr',return_value=1.):
            self.assertIsNone(crypto.setup(bars,103.,103.05))
