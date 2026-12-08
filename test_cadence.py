import unittest
from datetime import datetime, timezone
from unittest.mock import patch, Mock
import cadence_scheduler as clock


def epoch(text):
    return datetime.fromisoformat(text.replace('Z','+00:00')).timestamp()


class FakeTime:
    def __init__(self, start): self.value=start
    def now(self): return self.value
    def sleep(self, seconds): self.value += seconds


class FakeGitHub:
    def __init__(self, timer, fail=None):
        self.timer=timer;self.events=[];self.cursor=None;self.fail=fail;self.failed=False
    def dispatch(self, name):
        if name==self.fail and not self.failed:
            self.failed=True
            raise RuntimeError('temporary outage')
        self.events.append((name,self.timer.now()))
    def handoff(self, cursor): self.cursor=dict(cursor)


class CadenceTests(unittest.TestCase):
    def test_offsets_rollover_and_no_weekend_stock_orders(self):
        t=epoch('2026-11-01T17:59:59Z')
        self.assertEqual(clock.utc(clock.next_slot(t,300,180)),'2026-11-01T18:03:00+00:00')
        self.assertEqual(clock.utc(clock.next_slot(t,600,120)),'2026-11-01T18:02:00+00:00')
        self.assertFalse(clock.stock_slot(t))
        self.assertTrue(clock.stock_slot(epoch('2026-11-02T14:22:00Z')))
        self.assertTrue(clock.stock_slot(epoch('2026-07-01T13:22:00Z')))
        self.assertFalse(clock.stock_slot(epoch('2026-11-01T14:22:00Z')))
    def test_no_weekend_or_retired_automatic_dispatch(self):
        timer=FakeTime(epoch('2026-11-01T17:41:50Z'));gh=FakeGitHub(timer)
        clock.run(gh,4200,now=timer.now,sleep=timer.sleep)
        self.assertEqual(gh.events, [])
        self.assertEqual(set(gh.cursor), {'robinhood.yml'})
    def test_weekday_stock_sends_once_before_625_pacific(self):
        timer=FakeTime(epoch('2026-11-02T14:00:00Z'));gh=FakeGitHub(timer)
        clock.run(gh,3600,now=timer.now,sleep=timer.sleep)
        starts=[t for name,t in gh.events if name=='robinhood.yml']
        self.assertEqual(starts,[epoch('2026-11-02T14:22:00Z')])

    def test_old_five_minute_cursor_moves_to_new_grid(self):
        timer=FakeTime(epoch('2026-11-02T14:07:00Z'));gh=FakeGitHub(timer)
        old={'crypto.yml':epoch('2026-11-02T14:08:00Z'),
             'robinhood.yml':epoch('2026-11-02T14:09:00Z'),
             'news.yml':epoch('2026-11-02T14:16:00Z')}
        clock.run(gh,60,cursor=old,now=timer.now,sleep=timer.sleep)
        self.assertFalse(gh.events)
        self.assertNotIn('crypto.yml', gh.cursor)
        self.assertEqual(gh.cursor['robinhood.yml'],epoch('2026-11-02T14:22:00Z'))

    def test_handoff_catches_slot_crossed_during_worker_startup(self):
        timer=FakeTime(epoch('2026-11-02T14:21:50Z'));first=FakeGitHub(timer)
        clock.run(first,5,now=timer.now,sleep=timer.sleep)
        timer.sleep(20)  # new worker begins after the 14:22 stock slot
        second=FakeGitHub(timer)
        clock.run(second,10,cursor=first.cursor,now=timer.now,sleep=timer.sleep)
        self.assertEqual([n for n,t in second.events],['robinhood.yml'])
        self.assertGreaterEqual(second.events[0][1],epoch('2026-11-02T14:22:00Z'))
    def test_transient_dispatch_failure_retries_without_losing_slot(self):
        timer=FakeTime(epoch('2026-11-02T14:21:50Z'));gh=FakeGitHub(timer,fail='robinhood.yml')
        clock.run(gh,100,now=timer.now,sleep=timer.sleep)
        self.assertEqual([t for n,t in gh.events if n=='robinhood.yml'],[epoch('2026-11-02T14:22:15Z')])
        self.assertFalse(any(n=='scanner.yml' for n,t in gh.events))
    def test_self_dispatch_payload_uses_supported_workflow_inputs(self):
        with patch.dict('os.environ',{'GITHUB_REPOSITORY':'test/repo','GH_TOKEN':'not-real'}):
            gh=clock.GitHub()
        gh.call=Mock()
        cursor={name:1234 for name in clock.CADENCES}
        gh.handoff(cursor)
        import json
        payload=gh.call.call_args.args[2]
        self.assertEqual(json.loads(payload['inputs']['cursor']),cursor)
        self.assertEqual(payload['ref'],'main')
    def test_handoff_rejection_is_not_reported_as_success(self):
        timer=FakeTime(epoch('2026-11-01T17:41:50Z'));gh=FakeGitHub(timer)
        gh.handoff=Mock(side_effect=RuntimeError('permission denied'))
        with self.assertRaises(RuntimeError):clock.run(gh,1,now=timer.now,sleep=timer.sleep)

    def test_rolling_upgrade_keeps_stock_and_discards_retired_dispatches(self):
        timer=FakeTime(epoch('2026-11-02T14:22:05Z'));gh=FakeGitHub(timer)
        old={'robinhood.yml':epoch('2026-11-02T14:22:00Z'), 'crypto.yml':1234,
             'news.yml':1234,'scanner.yml':1234}
        clock.run(gh,20,cursor=old,now=timer.now,sleep=timer.sleep)
        self.assertEqual([name for name,t in gh.events],['robinhood.yml'])
        self.assertEqual(set(gh.cursor),{'robinhood.yml'})

    def test_legacy_workflows_do_not_send_automatically(self):
        from pathlib import Path
        files = Path(__file__).parent / '.github/workflows'
        paper=(files/'crypto.yml').read_text()
        headlines=(files/'news.yml').read_text()
        self.assertIn('if: ${{ false }}',paper)
        self.assertIn("github.actor != 'github-actions[bot]'",headlines)
        self.assertNotIn('  push:',headlines)
        self.assertNotIn('  schedule:',headlines)
    def test_unknown_or_invalid_resume_cursor_is_rejected(self):
        timer=FakeTime(epoch('2026-11-01T17:45:50Z'));gh=FakeGitHub(timer)
        cursor={name:1234 for name in clock.CADENCES}
        for bad in (dict(cursor,unknown=1234),dict(cursor,**{'news.yml':True})):
            with self.assertRaises(ValueError):
                clock.run(gh,1,cursor=bad,now=timer.now,sleep=timer.sleep)

if __name__=='__main__':unittest.main()
