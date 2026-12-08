from datetime import datetime, timedelta, timezone
import unittest

import opening_asset_scan as scan


class OpeningAssets(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,9,14,24,10,tzinfo=timezone.utc)

    def test_off_hours_scores_recent_daily_bars_as_watch_only(self):
        rows = {'AAPL':[
                  {'t':'2026-12-07T05:00:00Z','c':100,'v':10},
                  {'t':'2026-12-08T05:00:00Z','c':102,'v':10},
                  {'t':'2026-12-09T05:00:00Z','c':999,'v':10}]}
        def get(url, opts):
            return {'bars':rows} if url.endswith('/bars') else {'news':[]}
        r=scan.latest_stock_watch(self.now,get,['AAPL'])
        self.assertIn('AAPL +2.0%',r)
        self.assertNotIn('999',r)
        self.assertNotIn('BUY',r)

    def spy(self, coin_ask=102.03, stale=False):
        bars=[]
        start=self.now.replace(minute=35,hour=12,second=0)
        for idx in range(21):
            px=102 if idx==20 else 100.8
            bars.append(dict(t=(start+scan.BAR*idx).isoformat(),c=px,h=px,l=px-.10,
                             v=300 if idx==20 else 100))
        def get(url, opts=None):
            if url.endswith('/bars'): return {'bars':{'BTC/USD':bars}}
            t=(self.now-timedelta(seconds=75 if stale else 1)).isoformat()
            if url.endswith('/quotes'):
                return {'quotes':{'BTC/USD':{'t':t,'bp':102,'ap':102.04}}}
            if url.endswith('/ticker'):
                return {'time':self.now.isoformat(),'bid':102,'ask':coin_ask}
            self.fail(url)
        return get

    def test_crypto_buy_requires_venue_confirmation(self):
        r=scan.crypto_report(self.now,self.spy(),lambda:self.now)
        self.assertIn('BTC/USD | BUY only',r)
        self.assertIn('Coinbase ask',r)

    def test_no_crypto_buy_with_mismatched_venues_or_stale_quotes(self):
        for source in (self.spy(103),self.spy(stale=True)):
            r=scan.crypto_report(self.now,source,lambda:self.now)
            self.assertIn('NO CRYPTO BUY',r)
            self.assertNotIn(' | BUY only',r)


if __name__=='__main__':
    unittest.main()
