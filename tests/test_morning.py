from datetime import datetime, timedelta
import os
import json
import subprocess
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
        for key in ('EDITION','RECEIPT','COVERAGE'):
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

    def test_overnight_trigger_survives_until_news_runner(self):
        for day in ("2027-01-01", "2026-03-29", "2026-10-25"):
            self.clock = datetime.fromisoformat(day+"T00:42:00").replace(tzinfo=morning.MADRID)
            morning.head_start()
            self.assertEqual(self.clock.strftime("%H:%M"), "03:00")
            morning.gate()
            self.assertEqual(self.clock.strftime("%H:%M"), "05:00")
        self.clock = self.clock.replace(hour=0)
        morning.RECEIPT.write_text(self.clock.date().isoformat())
        morning.head_start()
        self.assertEqual(self.clock.hour, 0)

    def test_gate_and_duplicate(self):
        self.clock=self.clock.replace(hour=3)
        morning.gate()
        self.assertEqual(self.clock.strftime('%H:%M'),'05:00')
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

    def stage_first(self):
        story = dict(title="Balance",url="https://example.org/1",que_paso="Uno.",lectura="Dos.",conclusion="Tres.")
        self.first = {"count":1,"generated":"2026-12-22T06:00:00+01:00","articles":[story]}
        self.report = [{"url":story["url"],"status":"complete"},{"url":"https://example.org/2","status":"validation"}]
        morning.EDITION.write_text(json.dumps(self.first))
        morning.COVERAGE.write_text(json.dumps(self.report))

    def stage_more(self,cmd,cwd,env,timeout,check):
        self.assertEqual(self.clock.strftime("%H:%M"), "05:45")
        self.assertEqual(timeout,900)
        self.assertTrue(check)
        self.assertEqual(env["NEWS_BUDGET_SECONDS"],"825")
        self.assertEqual(env["INCLUDE_FRESH"],"true")
        src = Path(env["RETRY_FOLDER"])
        self.assertEqual(json.loads((src/"news.json").read_text()),self.first)
        self.assertEqual(json.loads((src/"coverage.json").read_text()),self.report)
        extra = dict(self.first["articles"][0],url="https://example.org/2",title="Seguimiento")
        second = dict(self.first,articles=[*self.first["articles"],extra],count=2)
        (cwd/"data/news.json").write_text(json.dumps(second))
        (cwd/"coverage.json").write_text(json.dumps([dict(x,status="complete") for x in self.report]))

    def test_scheduled_recovery_before_single_delivery(self):
        self.stage_first()
        def build(*args, **kwargs):
            if kwargs["env"]["MORNING_ROUND"] == "1":
                self.stage_more(*args, **kwargs)
            else:
                self.no_gain(*args, **kwargs)
        with patch("morning.subprocess.run", side_effect=build) as runs:
            morning.recover()
        self.assertEqual(runs.call_count,5)
        self.assertEqual(json.loads(morning.EDITION.read_text())["count"],2)
        self.assertEqual(json.loads(morning.COVERAGE.read_text())[1]["status"],"complete")
        morning.deliver()
        morning.deliver()
        self.assertEqual(self.clock.strftime("%H:%M"),"07:00")
        self.assertEqual(len(self.generate_email_html.call_args.args[0]),2)
        self.send_email.assert_called_once()

    def test_timed_out_recovery_keeps_valid_edition(self):
        self.stage_first()
        def fail(*args,**kwargs):
            (kwargs["cwd"]/"data/news.json").write_text("partial")
            raise subprocess.TimeoutExpired("news",60)
        with patch("morning.subprocess.run",side_effect=fail) as runs:
            morning.recover()
        self.assertEqual(runs.call_count,5)
        self.assertEqual(json.loads(morning.EDITION.read_text()),self.first)
        self.assertEqual(json.loads(morning.COVERAGE.read_text()),self.report)
        morning.deliver()
        self.assertEqual(self.clock.strftime("%H:%M"),"07:00")
        self.send_email.assert_called_once()

    def test_reject_changed_stale_or_duplicate(self):
        self.stage_first()
        item=self.first["articles"][0]
        for version in (dict(self.first,articles=[dict(item,conclusion="Changed")]),
                        dict(self.first,count=2,articles=[item,item]),
                        dict(self.first,generated="2026-12-21T06:12:00+01:00")):
            with self.assertRaises(ValueError):
                morning.verified_gain(self.first,version,self.report,self.clock.date())
        self.assertEqual(morning.verified_gain(self.first,self.first,self.report,self.clock.date()),0)

    def test_preview_sent_and_late_runs_never_start_recovery(self):
        self.stage_first()
        with patch("morning.subprocess.run") as run:
            with patch.dict(os.environ,GITHUB_EVENT_NAME="workflow_dispatch",DELIVERY="false"):
                morning.recover()
            morning.RECEIPT.write_text("2026-12-22")
            morning.recover()
            morning.RECEIPT.write_text("2026-12-21")
            self.clock=self.clock.replace(hour=6,minute=50)
            morning.recover()
            run.assert_not_called()
        self.assertFalse(self.waits)

    def test_late_start_reduces_first_and_second_budget(self):
        self.stage_first()
        self.clock=self.clock.replace(hour=6,minute=22)
        morning.gate()
        self.assertIn("first_seconds=600",Path(os.environ["GITHUB_OUTPUT"]).read_text())
        self.clock=self.clock.replace(hour=6,minute=45)
        with patch("morning.subprocess.run",side_effect=subprocess.TimeoutExpired("news",300)) as run:
            morning.recover()
            self.assertEqual(run.call_count,1)
            self.assertEqual(run.call_args.kwargs["timeout"],300)
            self.assertEqual(run.call_args.kwargs["env"]["NEWS_BUDGET_SECONDS"],"225")

    def no_gain(self, cmd, cwd, env, timeout, check):
        source = Path(env["RETRY_FOLDER"])
        (cwd/"data/news.json").write_bytes((source/"news.json").read_bytes())
        (cwd/"coverage.json").write_bytes((source/"coverage.json").read_bytes())

    def test_full_morning_with_failures_and_late_arrivals(self):
        self.stage_first()
        self.clock=self.clock.replace(hour=5,minute=10)
        times = []
        def build(cmd,cwd,env,timeout,check):
            times.append(self.clock.strftime("%H:%M"))
            src = Path(env["RETRY_FOLDER"])
            edition = json.loads((src/"news.json").read_text())
            report = json.loads((src/"coverage.json").read_text())
            i = len(times)
            self.assertEqual(env["INCLUDE_FRESH"],"true")
            self.assertEqual(env["REVIEW_DRAFT"],"false")
            self.assertEqual(env["FINAL_ROUND"],"true" if i==7 else "false")
            if i==2:
                raise subprocess.TimeoutExpired(cmd,timeout)
            if i==3:
                (cwd/"coverage.json").write_text("partial")
                (cwd/"data/news.json").write_text("partial")
                return
            if i==4:
                edition["articles"][0]["title"]="Unapproved change"
            elif i==5:
                report.append(dict(url="https://example.org/new",status="unavailable"))
            else:
                if i==6:
                    self.assertEqual(report[-1]["url"],"https://example.org/new")
                item=dict(edition["articles"][0],url=f"https://example.org/extra{i}")
                edition["articles"].append(item)
                edition["count"]+=1
                report.append(dict(url=item["url"],status="complete"))
            (cwd/"coverage.json").write_text(json.dumps(report))
            (cwd/"data/news.json").write_text(json.dumps(edition))
            self.clock += timedelta(minutes=3)
        with patch("morning.subprocess.run",side_effect=build):
            morning.recover()
        self.assertEqual(times,["05:15","05:30","05:45","06:00","06:15","06:30","06:42"])
        data=json.loads(morning.EDITION.read_text())
        self.assertEqual(data["count"],4)
        self.assertEqual(data["articles"][0],self.first["articles"][0])
        morning.deliver()
        morning.deliver()
        self.send_email.assert_called_once()
        self.assertEqual(self.clock.strftime("%H:%M"),"07:00")

    def test_rehearsal_never_sends_or_waits(self):
        self.stage_first()
        with self.assertRaises(ValueError):
            morning.recover(True)
        with patch.dict(os.environ,GITHUB_EVENT_NAME="workflow_dispatch",DELIVERY="false"), \
             patch("morning.subprocess.run",side_effect=self.no_gain) as runs:
            morning.recover(True)
            morning.deliver()
            self.assertEqual(runs.call_count,2)
            self.assertFalse(self.waits)
            self.send_email.assert_not_called()

    def test_late_result_is_not_promoted(self):
        self.stage_first()
        self.clock=self.clock.replace(hour=6,minute=47)
        def late(cmd,cwd,env,timeout,check):
            self.assertEqual(timeout,180)
            data = dict(self.first, count=2, articles=self.first["articles"]+[
                dict(self.first["articles"][0],url=self.report[-1]["url"])])
            (cwd/"data/news.json").write_text(json.dumps(data))
            (cwd/"coverage.json").write_text(json.dumps([dict(x,status="complete") for x in self.report]))
            self.clock += timedelta(minutes=4)
        with patch("morning.subprocess.run",side_effect=late):
            morning.recover()
        self.assertEqual(json.loads(morning.EDITION.read_text()),self.first)
        self.assertEqual(json.loads(morning.COVERAGE.read_text()),self.report)
