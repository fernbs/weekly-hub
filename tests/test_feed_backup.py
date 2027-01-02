"""Offline checks for the two optional feed readers and the single full delivery."""
from datetime import datetime, timedelta
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

import requests
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import news_aggregator as news
import morning
import edition_file


class FeedBackup(unittest.TestCase):
    def setUp(self):
        self.src = next(x for x in news.SOURCES if x["name"]=="Hipertextual")
        self.date = datetime(2026,1,1)
        self.item = dict(title="Avances en el laboratorio",link="https://hipertextual.com/ciencia/a",
                         pubDate="2026-01-01 01:00:00",content="<p>Datos públicos</p>")
        self.response = Mock()
        self.response.json.return_value = dict(status="ok",feed={"url":self.src["url"]},items=[
            self.item,dict(self.item,link="https://hipertextual.com@other.example/test"),
            dict(self.item,pubDate="unknown")])

    def test_public_feed_on_unavailable_origin(self):
        with patch.dict(os.environ,PUBLIC_FEED_BACKUP="1"),patch.object(
                requests,"get",side_effect=[requests.HTTPError(),self.response]) as get:
            entries = list(news.feed_entries(self.src,{},self.date))
            self.assertEqual([x.link for x in entries],[self.item["link"]])
            self.assertEqual(get.call_args.kwargs["params"],dict(rss_url=self.src["url"]))

    def test_no_backup_if_origin_fresh(self):
        live=Mock(content=b"""<rss><channel><item><link>https://hipertextual.com/post</link>
            <pubDate>Thu, 01 Jan 2026 01:00:00 GMT</pubDate></item></channel></rss>""")
        with patch.dict(os.environ,PUBLIC_FEED_BACKUP="1"),patch.object(requests,"get",return_value=live) as get:
            self.assertEqual(len(list(news.feed_entries(self.src,{},self.date))),1)
            get.assert_called_once()

    def test_public_caption_complements_the_lead_only_for_the_same_story(self):
        item=dict(title="Ferry service resumes",summary="Ferry crews returned to work on Monday.",
                  media_content=[{"medium":"image"}])
        lead=item["summary"]
        fact="The ferry terminal in Dover now has eight boarding gates available to passengers."
        for caption,expected in [(fact,lead+"\n"+fact),("File photo. "+fact,lead),
                ("A separate story about the London stock market closing early.",lead),(lead,lead)]:
            item["content"]=[{"type":"text/plain","value":caption}]
            self.assertEqual(news.rss_text(item,"New York Times"),expected)

    def test_section_rss_independent_of_listing(self):
        src=next(x for x in news.SOURCES if x["name"]=="Europa Press Ciencia")
        with patch.object(requests,"get",side_effect=[requests.HTTPError(),Mock(content=b"<rss/>")]) as get:
            list(news.feed_entries(src,{},self.date))
            self.assertEqual(get.call_args.args[0],"https://www.europapress.es/rss/rss.aspx?ch=298")

    def test_live_and_local_merge_once_even_with_one_bad_file(self):
        stamp = datetime.utcnow()-timedelta(minutes=30)
        entry = news.feedparser.FeedParserDict(title=self.item["title"],link=self.item["link"],
                      published_parsed=stamp.timetuple(),summary="Corto")
        local = dict(source=self.src["name"],title="Otro título",url=entry.link,
                     date=stamp.isoformat(),description="Texto público más completo")
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,MORNING_FEEDS=folder), \
                patch.object(news,"SOURCES",[self.src]),patch.object(news,"feed_entries",return_value=[entry]):
            Path(folder,"one.json").write_text(json.dumps([local]))
            Path(folder,"two.json").write_text("bad")
            rows,_ = news.fetch_articles()
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]["title"],entry.title)
            self.assertEqual(rows[0]["description"],local["description"])

    def test_missing_mac_is_optional_and_stale_runs_are_ignored(self):
        yesterday=(morning.now()-timedelta(days=1)).isoformat()
        old=dict(displayTitle="Madrid public feeds",createdAt=yesterday,databaseId=123)
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,MORNING_FEEDS=folder,GH_TOKEN="fake"), \
                patch.object(subprocess,"check_output",side_effect=[json.dumps([old]),subprocess.TimeoutExpired("gh",8)]) as gh:
            morning.sync_feeds()
            morning.sync_feeds()
            self.assertEqual(gh.call_count,2)
            self.assertEqual(list(Path(folder).iterdir()),[])

    def test_one_message_has_complete_edition_even_if_pdf_unavailable(self):
        brief=dict(source="Fuente",title="Una noticia",url=self.item["link"],
                   que_paso="Uno.",lectura="Dos.",conclusion="Tres.")
        with patch.object(edition_file,"pdf",side_effect=ImportError()):
            file=edition_file.attachment([brief]*135+[dict(brief,title="La última")],self.date)
        self.assertTrue(file[0].endswith(".txt"))
        self.assertIn("136. Fuente · La última",file[1].decode())
        with patch.dict(os.environ,GMAIL_EMAIL="from@example.org",GMAIL_PASSWORD="test",
                        RECIPIENT_EMAIL="to@example.org"),patch.object(news.smtplib,"SMTP_SSL") as smtp:
            self.assertTrue(news.send_email("Asunto","HTML",file))
            sent=smtp.return_value.send_message
            sent.assert_called_once()
            html,attached=sent.call_args.args[0].get_payload()
            self.assertEqual(html.get_content_type(),"text/html")
            self.assertEqual(attached.get_payload(decode=True),file[1])
            self.assertEqual(attached.get_filename(),file[0])
