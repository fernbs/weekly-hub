from datetime import datetime
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import morning


class Morning(unittest.TestCase):
    def test_timezone_and_both_clock_changes(self):
        for day, utc in [('2026-03-29', 5), ('2026-10-25', 6), ('2026-12-22', 6)]:
            start = datetime.fromisoformat(day + 'T03:01:00+00:00')
            self.assertEqual(morning.action(start, None), 'morning')
            self.assertEqual(morning.target(start).astimezone(start.tzinfo).hour, utc)

    def test_late_duplicate_and_manual(self):
        start = datetime.fromisoformat('2026-12-22T06:35:00+01:00')
        self.assertEqual(morning.action(start, start), 'skip')
        self.assertEqual(morning.action(start, start, manual=True), 'preview')
        self.assertEqual(morning.action(start.replace(hour=8), None), 'preview')
        self.assertEqual(morning.action(start.replace(hour=0), None), 'skip')

    def test_send_only_in_morning_minute(self):
        date = datetime.fromisoformat('2026-12-22T06:35:00+01:00')
        payload = '{"generated":"2026-12-22T06:30:00+01:00","articles":[{}]}'
        with patch.object(Path, 'read_text', return_value=payload), patch('morning.now', return_value=date), \
             patch('morning.wait_until'), patch('news_aggregator.generate_email_html', return_value='Body'), \
             patch('news_aggregator.send_email') as send, patch.dict(os.environ, GITHUB_EVENT_NAME='schedule'), \
             patch('morning.time.time') as clock:
            clock.return_value = morning.target(date).timestamp() + 61
            with self.assertRaises(SystemExit):
                morning.deliver()
            send.assert_not_called()
            clock.return_value -= 61
            morning.deliver(preview=True)
            send.assert_not_called()
            morning.deliver()
            send.assert_called_once()
            os.environ['GITHUB_EVENT_NAME'] = 'workflow_dispatch'
            morning.deliver()
            send.assert_called_once()
