import copy
from datetime import timedelta, datetime
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import sports_engine as sports
from test_scanner import NOW, event, market


def bbo(bid='.50',ask='.51'):
    return {'marketData':{'state':'MARKET_STATE_OPEN','bestBid':{'value':bid,'currency':'USD'},
                          'bestAsk':{'value':ask,'currency':'USD'},'lastPriceSample':{'ts':NOW.isoformat()}}}


class BuySignals(unittest.TestCase):
    def setUp(self):
        self.me = market()
        self.ev = event((1.6,2.5))
        self.me['marketType'] = 'moneyline'
        for side in self.me['marketSides']:
            side['team']['league'] = 'nba'

    def test_spread_requires_exact_half_point_and_overtime_match(self):
        m = copy.deepcopy(self.me)
        m.update(marketType='spreads',line=-3.5,sportsMarketType='basketball_team_full_game_spread',
                 description='Overtime is included if played.')
        for s in m['marketSides']:
            s['description'] = '-3.50' if s['long'] else '+3.50'
        for b in self.ev['bookmakers']:
            old = b['markets'][0]
            outcomes = [{**o,'point':-3.5 if o['name']==self.ev['home_team'] else 3.5} for o in old['outcomes']]
            b['markets'].append({**old,'key':'spreads','outcomes':outcomes})
        self.assertTrue(sports.evaluate(m,bbo()['marketData'],self.ev,NOW))
        other_handicap=copy.deepcopy(self.ev)
        other_handicap['bookmakers'][0]['markets'][-1]['outcomes'][0]['point']=-4.5
        self.assertIsNone(sports.spread_consensus(m,other_handicap,NOW))
        m['description']='Regulation only'
        self.assertIsNone(sports.spread_consensus(m,self.ev,NOW))

    def run_fixture(self, quote_seq):
        seq=iter(quote_seq)
        def fake(_meth,url,_service,**kw):
            if 'usage' in kw:
                kw['usage'].update({'x-requests-used':0,'x-requests-remaining':500})
            if url.endswith('/sports'): return [{'key':'basketball_nba','active':True,'title':'NBA'}]
            if url.endswith('/odds'): return [self.ev]
            return next(seq)
        with (tempfile.TemporaryDirectory() as d, patch.object(sports,'discover',side_effect=lambda _n,kind='moneyline':[self.me] if kind=='moneyline' else []),
              patch.object(sports,'request_json',side_effect=fake), patch.object(sports,'required_env',return_value='fixture'),
              patch.object(sports,'Path',return_value=Path(d)/'state.json'), patch.object(sports,'datetime',wraps=datetime) as dt):
            dt.now.return_value = NOW
            return sports.run(NOW)[0]

    def test_report_never_labels_negative_edges_as_buys(self):
        result=self.run_fixture([bbo('.60','.61')])
        self.assertIn('SPORTS SCAN | NO BUY',result)
        self.assertNotIn('VERIFIED BUY',result)
        self.assertIn('PASS |',result)

    def test_price_must_pass_second_quote(self):
        self.assertIn('SPORTS SCAN | NO BUY', self.run_fixture([bbo(),bbo('.60','.61')]))
        self.assertIn('BUY | Boston Celtics ML', self.run_fixture([bbo(),bbo()]))


if __name__ == '__main__':
    unittest.main()
