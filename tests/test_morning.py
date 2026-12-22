from datetime import datetime
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import morning


class Morning(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for key in ('EDITION','RECEIPT'):
            p = patch.object(morning,key,Path(folder.name)/key)
            p.start()
            self.addCleanup(p.stop)
        morning.EDITION.write_text('{"generated":"2026-12-22T05:42:00+01:00","articles":[{}]}')
        morning.RECEIPT.write_text('2026-12-21')
        self.clock = datetime.fromisoformat('2026-12-22T05:43:00+01:00')
        self.waits = []
        def wait(t):
            self.waits.append(t)
            self.clock = max(self.clock,t)
        for key,kwargs in [
            ('morning.now',dict(side_effect=lambda:self.clock)),
            ('morning.wait_until',dict(side_effect=wait)),
            ('morning.time.sleep',{}),
            ('news_aggregator.generate_email_html',dict(return_value='Body')),
            ('news_aggregator.send_email',dict(return_value=True))]:
            p=patch(key,**kwargs)
            setattr(self,key.split('.')[-1],p.start())
            self.addCleanup(p.stop)
        env = patch.dict(os.environ, GITHUB_EVENT_NAME='schedule',DELIVERY='false',
                         GITHUB_OUTPUT=str(Path(folder.name)/'out'))
        env.start()
        self.addCleanup(env.stop)

    def test_timezone_and_both_clock_changes(self):
        for day, utc in [('2026-03-29', 5), ('2026-10-25', 6), ('2026-12-22', 6)]:
            start = datetime.fromisoformat(day + 'T03:01:00+00:00')
            self.assertEqual(morning.action(start, None), 'morning')
            self.assertEqual(morning.target(start).astimezone(start.tzinfo).hour, utc)

    def test_gate_and_duplicate(self):
        self.clock=self.clock.replace(hour=3)
        morning.gate()
        self.assertEqual(self.clock.strftime('%H:%M'),'05:30')
        morning.deliver()
        self.assertEqual(self.clock.strftime('%H:%M'),'07:00')
        self.assertEqual(morning.action(self.clock,morning.RECEIPT.read_text().strip()),'skip')
        morning.deliver()
        self.send_email.assert_called_once()
        self.assertEqual(morning.action(self.clock.replace(hour=0),None),'skip')

    def test_late_catches_up_even_after_breakfast(self):
        self.clock=self.clock.replace(hour=8)
        self.assertEqual(morning.action(self.clock,None),'morning')
        morning.deliver()
        self.send_email.assert_called_once()

    def test_manual_and_mac_recovery(self):
        os.environ['GITHUB_EVENT_NAME']='workflow_dispatch'
        morning.deliver()
        self.send_email.assert_not_called()
        os.environ['DELIVERY']='true'
        morning.deliver(preview=True)
        self.send_email.assert_not_called()
        morning.deliver()
        morning.deliver()
        self.send_email.assert_called_once()

    def test_retry_after_smtp_failure(self):
        self.send_email.side_effect=[False,False,True]
        morning.deliver()
        self.assertEqual(self.send_email.call_count,3)
        self.assertEqual(morning.RECEIPT.read_text().strip(),'2026-12-22')

    def test_next_run_after_failures(self):
        self.send_email.return_value=False
        with self.assertRaises(SystemExit):
            morning.deliver()
        self.assertEqual(morning.RECEIPT.read_text(),'2026-12-21')
        self.send_email.return_value=True
        morning.deliver()
        self.assertEqual(self.send_email.call_count,6)

    def test_stale_not_sent(self):
        self.clock=self.clock.replace(day=23)
        with self.assertRaises(SystemExit):
            morning.deliver()
        self.send_email.assert_not_called()
