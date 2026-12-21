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

    def test_one_line_scheduled_alert_needs_a_verified_setup(self):
        watch = []
        detail = stock.evaluate(self.now, self.get, lambda: self.now,
                                ['AAPL'], watch=watch)
        self.assertEqual(len(watch), 1)
        ticker, ceiling, expires_at = watch[0]
        self.assertGreater(expires_at, self.now)
        self.assertLessEqual(expires_at, self.now + stock.FRESH)
        self.assertEqual(ticker, 'AAPL')
        self.assertIn(f"${ceiling:.2f}", detail)
        self.assertEqual(stock.scheduled_message(detail, watch),
                         f"WATCH AAPL under ${ceiling:.2f} | Volume and trend confirmed")
        self.assertEqual(stock.scheduled_message('required data unavailable', []),
                         'PASS | Required market data unavailable')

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
        self.assertIn('NO STOCK BUY | Using historical stock watch', stock.evaluate(self.now, closed, symbols=['AAPL']))

    def make_premarket(self):
        self.now = self.now.replace(hour=14, minute=24, second=10)
        self.open = self.now.replace(hour=14, minute=30, second=0)
        start = self.now.replace(hour=13, minute=0, second=0)
        for name in self.bars:
            is_stock = name == 'AAPL'
            self.bars[name] = [{'t': (start+i*stock.BAR).isoformat(),
                                'c': 101 if is_stock and i == 15 else 100,
                                'h': 101 if is_stock and i == 15 else 100,
                                'v': 2600 if is_stock and i == 15 else 1000,
                                'vw': 101 if is_stock and i == 15 else 100}
                               for i in range(16)]
        self.q = self.snap()
        self.q['AAPL']['prevDailyBar'] = {'t':(self.now-timedelta(days=1)).isoformat(),'c':99}
        self.article['created_at'] = (self.now-timedelta(hours=1)).isoformat()
        self.sec['filings']['recent']['acceptanceDateTime'][0] = self.article['created_at']

    def test_premarket_sip_is_usable_while_regular_clock_closed(self):
        self.make_premarket()
        def get(url, params=None):
            if url == stock.CLOCK:
                return {'is_open':False, 'next_open':self.open.isoformat()}
            return self.get(url, params)
        report = stock.evaluate(self.now, get, symbols=['AAPL'], require_premarket=True)
        self.assertIn('PREMARKET | SIP', report)
        self.assertIn('AAPL | BUY only', report)
        self.assertIn('gap +2.0%', report)

    def test_premarket_denied_sip_falls_back_to_live_iex(self):
        self.make_premarket()
        def get(url, params=None):
            if url == stock.CLOCK:
                return {'is_open':False, 'next_open':self.open.isoformat()}
            if (params or {}).get('feed') == 'sip':
                raise stock.ScannerError('subscription denied')
            return self.get(url, params)
        report = stock.evaluate(self.now, get, symbols=['AAPL'], require_premarket=True)
        self.assertIn('PREMARKET | IEX', report)
        self.assertIn('AAPL | BUY only', report)

    def test_premarket_without_confirmed_prior_close_never_calls_buy(self):
        self.make_premarket()
        self.q['AAPL'].pop('prevDailyBar')
        def get(url, params=None):
            if url == stock.CLOCK:
                return {'is_open':False, 'next_open':self.open.isoformat()}
            return self.get(url, params)
        report = stock.evaluate(self.now, get, symbols=['AAPL'], require_premarket=True)
        self.assertIn('NO BUY', report)
        self.assertNotIn('BUY only', report)

    def test_scheduled_run_after_open_never_uses_regular_session(self):
        report = stock.evaluate(self.now, self.get, symbols=['AAPL'], require_premarket=True)
        self.assertIn('Opening window passed', report)
        self.assertEqual(self.calls,[stock.CLOCK])

    def test_premarket_benchmark_or_quote_never_allows_stale_buy(self):
        self.make_premarket()
        self.bars['SPY'].pop()
        def get(url, params=None):
            if url == stock.CLOCK:
                return {'is_open':False, 'next_open':self.open.isoformat()}
            return self.get(url, params)
        report = stock.evaluate(self.now, get, symbols=['AAPL'], require_premarket=True)
        self.assertIn('SPY above-VWAP check not confirmed', report)
        self.assertNotIn('BUY only', report)

    def test_entrypoint_reports_data_outage_without_placing_orders(self):
        with (patch.dict('os.environ', {'TELEGRAM_BOT_TOKEN':'fixture', 'TELEGRAM_CHAT_ID':'fixture'}),
             patch.object(stock, 'evaluate', side_effect=stock.ScannerError('invalid data')),
             patch.object(stock, 'telegram_token', return_value='fixture'),
             patch.object(stock, 'crypto_report', return_value='CRYPTO fixture'),
             patch.object(stock, 'latest_stock_watch', return_value='WATCH fixture'),
             patch.object(stock, 'send_telegram') as send):
            stock.main()
        send.assert_called_once()
        self.assertIn('NO STOCK BUY | A required stock feed was unavailable', send.call_args.args[2])
        self.assertIn('CRYPTO fixture', send.call_args.args[2])
        self.assertIn('WATCH fixture', send.call_args.args[2])


if __name__ == '__main__':
    unittest.main()
