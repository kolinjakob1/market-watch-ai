import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import robinhood_scanner as stock


class StockAlerts(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 9, 16, 34, tzinfo=timezone.utc)
        self.open = self.now.replace(hour=14, minute=30)
        self.bars = {'AAPL': [], 'SPY': []}
        for idx in range(24):
            for symbol in self.bars:
                bullish = symbol == 'AAPL'
                v = 2400 if bullish and idx == 23 else 1000
                px = 100 + idx * .04 if bullish else 100
                self.bars[symbol].append({'t': (self.open+idx*stock.BAR).isoformat(),
                                          'c': px, 'v': v, 'vw': px})
        self.q = self.snap()
        self.article = {'symbols':['AAPL'], 'created_at':(self.now - timedelta(hours=1)).isoformat(),
                        'headline':'Apple beats earnings estimates', 'url':'https://example.com/primary-news'}
        self.sec = {'filings':{'recent':{'form':['8-K'], 'items':['2.02, 9.01'],
                    'accessionNumber':['0000320193-26-000010'],
                    'acceptanceDateTime':[self.article['created_at']]}}}
        self.calls = []

    def snap(self, q_age=5, ask=101.04):
        def q(bid, ask):
            return {'latestQuote':{'bp':bid, 'ap':ask, 'bs':1, 'as':1,
                    't':(self.now - timedelta(seconds=q_age)).isoformat()}}
        return {'AAPL':q(100.99, ask), 'SPY':q(100.23, 100.25)}

    def get(self, url, params=None):
        self.calls.append(url)
        if url == stock.CLOCK:
            return {'is_open':True, 'next_close':self.now.replace(hour=21, minute=0).isoformat()}
        if url.endswith('/bars'): return {'bars':self.bars}
        if url.endswith('/snapshots'): return self.q
        if url.endswith('/news'): return {'news':[self.article]}
        if url.endswith('company_tickers.json'): return {'0':{'ticker':'AAPL', 'cik_str':320193}}
        if url.endswith('CIK0000320193.json'): return self.sec
        self.fail('unexpected request ' + url)

    def test_conditional_buy_needs_both_sources_and_requote(self):
        result = stock.evaluate(self.now, self.get, symbols=['AAPL'])
        self.assertIn('AAPL | BUY only', result)
        self.assertIn('invalidate', result)
        self.assertIn('SEC corroboration:', result)
        self.assertEqual(2, sum(url.endswith('/snapshots') for url in self.calls))
        self.assertTrue(all('/orders' not in u for u in self.calls))

    def test_publisher_without_matching_primary_filing_is_not_a_buy(self):
        self.sec['filings']['recent']['items'] = ['9.01']
        result = stock.evaluate(self.now, self.get, symbols=['AAPL'])
        self.assertIn('NO BUY', result)
        self.assertIn('no matching SEC filing', result)

    def test_stale_quote_is_not_a_buy(self):
        self.q = self.snap(q_age=100)
        result = stock.evaluate(self.now, self.get, symbols=['AAPL'])
        self.assertIn('NO BUY', result)
        self.assertIn('no fresh uncrossed IEX quote', result)

    def test_drifting_price_is_blocked_on_final_quote(self):
        def shifted(url, params=None):
            if url.endswith('/snapshots') and url in self.calls:
                return self.snap(ask=102)
            return self.get(url, params)
        result = stock.evaluate(self.now, shifted, symbols=['AAPL'])
        self.assertIn('NO BUY', result)
        self.assertIn('moved on re-quote', result)

    def test_negative_or_multi_ticker_headline_cannot_confirm(self):
        for headline, symbols in [('Apple beats estimates but cuts guidance',['AAPL']),
                                  ('Apple beats earnings estimates',['AAPL','MSFT'])]:
            self.article.update(headline=headline,symbols=symbols)
            result = stock.evaluate(self.now, self.get, symbols=['AAPL'])
            self.assertIn('NO BUY', result)
            self.assertIn('conflicting or missing catalyst', result)

    def test_closed_still_generates_report_without_quote_requests(self):
        def closed(url):
            self.assertEqual(stock.CLOCK, url)
            return {'is_open':False, 'next_open':self.open.isoformat()}
        self.assertIn('NO BUY | Market closed', stock.evaluate(self.now, closed, symbols=['AAPL']))

    def test_entrypoint_reports_data_outage_without_placing_orders(self):
        with (patch.dict('os.environ', {'TELEGRAM_BOT_TOKEN':'fixture', 'TELEGRAM_CHAT_ID':'fixture'}),
             patch.object(stock, 'evaluate', side_effect=stock.ScannerError('invalid data')),
             patch.object(stock, 'telegram_token', return_value='fixture'),
             patch.object(stock, 'send_telegram') as send):
            stock.main()
        send.assert_called_once()
        self.assertIn('NO BUY | Required market data unavailable', send.call_args.args[2])


if __name__ == '__main__':
    unittest.main()
