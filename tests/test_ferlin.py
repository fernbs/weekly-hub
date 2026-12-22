"""Offline regression suite. Run python -m unittest discover -s tests."""
from datetime import datetime, timedelta
from pathlib import Path
import os
import sys
import unittest
from unittest.mock import patch, Mock

from bs4 import BeautifulSoup
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'scripts/plans')]
import news_aggregator as news
import news_evidence as evidence
import concerts_scraper as gigs
import taste_profile as tp
from src.scraper import EventScraper
from src.filters import EventFilter, is_junk_title, _is_within_window
from src.ai_enricher import AIEnricher
from src.email_generator import _serialize_event, match_photos


class News(unittest.TestCase):
    title = 'El plan de Groenlandia ante las amenazas de Trump'
    sentences = [
        'El primer ministro de Groenlandia preparó un plan de contingencia ante las amenazas de Trump.',
        'El Gobierno de Groenlandia estudió tres escenarios durante el mes de enero.',
        'Los responsables del plan informaron a 12 representantes locales.',
        'La revisión del plan de contingencia costará 25 millones de euros.',
    ]

    def test_only_source_text_even_if_ranker_invents_roles(self):
        for ids in ([0, 0, False, -1, 200, 'El expresidente Trump'], {'ids': 'bad'}, None):
            s = evidence.brief(self.title, self.sentences, 'article', ids)
            lines = [s['que_paso'], *s['datos']]
            self.assertTrue(set(lines) <= set(self.sentences))
            self.assertEqual(len(lines), len(set(lines)))
            self.assertEqual(s['conclusion'], '')

    def test_live_feed_number_alone_is_not_evidence(self):
        title = 'El pleno debate el impuesto a la banca'
        lines = ['La comisión abre el debate sobre la prórroga del impuesto a la banca.',
                 'La tarifa de los autobuses se reducirá el martes un 25%.',
                 'Los bancos abonarían el impuesto durante otros dos años.']
        self.assertEqual(evidence.brief(title, lines, 'article', [0,1,2])['datos'],[lines[2]])

    def test_historical_roles_and_negation_survive(self):
        text = 'En 2019, la entonces presidenta del consejo no aprobó la venta de la fábrica.'
        self.assertEqual(evidence.candidates('El consejo debate la venta', text), [text])

    def test_metacommentary_ads_and_truncation(self):
        for s in ('El artículo describe los datos sobre el plan de Groenlandia.',
                  'The article contains the latest figures on hiring.',
                  'Suscríbete para conocer la respuesta de los líderes de Groenlandia.',
                  'Las autoridades locales de Groenlandia dijeron el pasado martes que…'):
            self.assertFalse(evidence.candidates(self.title, s))

    def test_blocked_page_uses_only_same_feed(self):
        item = {'title': self.title, 'url': 'https://example.org/a', 'description': self.sentences[0]}
        with patch.object(requests, 'get', side_effect=requests.HTTPError('403')) as get:
            s, _ = news.summarize_article(item)
            self.assertEqual((s['origin'], s['datos'], s['que_paso']), ('rss', [], item['description']))
            get.assert_called_once()
            item['description'] = self.title
            self.assertIsNone(news.summarize_article(item)[0])

    def test_quota_or_malformed_json_does_not_remove_article(self):
        item = {'title': self.title, 'url': 'https://example.org/a'}
        for status in (200, 400, 429, 503):
            with patch.dict(os.environ, GROQ_API_KEY='test'), patch.object(news, '_disabled', False), \
                 patch.object(news, '_next_call', 0), patch.object(news, '_rank_calls', 0), \
                 patch.object(news, 'fetch_article_content_and_image', return_value=(' '.join(self.sentences), '')), \
                 patch.object(requests, 'post', return_value=Mock(status_code=status, headers={}, json=lambda: {})):
                s, _ = news.summarize_article(item)
                self.assertEqual(s['selection'], 'local')
                self.assertTrue(s['datos'])

    def test_no_boilerplate_or_other_site(self):
        r = requests.Response()
        r.status_code = 200
        r.url = 'https://example.org/a'
        r.encoding = 'utf-8'
        r._content = f'<article><p>{self.sentences[0]}</p><aside><p>{self.sentences[1]}</p></aside></article>'.encode()
        with patch.object(requests, 'get', return_value=r):
            self.assertEqual(news.fetch_article_content_and_image(r.url)[0], self.sentences[0])
            self.assertFalse(news.fetch_article_content_and_image('https://other.example/a')[0])

    def test_news_filter_excludes_sport_not_city(self):
        self.assertFalse(news.tp.is_news_noise('Barcelona abre un centro mundial de investigación del corazón'))
        self.assertTrue(news.tp.is_news_noise('El FC Barcelona gana la Liga'))


class Concerts(unittest.TestCase):
    def test_artist_tags_need_matching_band_and_genre(self):
        tags = {'@attr':{'artist':'Example'},'tag':[{'name':'swedish'},{'name':'doom metal'}]}
        with patch.object(requests,'get',return_value=Mock(status_code=200,json=lambda: {'toptags':tags})):
            self.assertEqual(gigs.fetch_genre_lastfm('Example','test'),'Doom Metal')
            self.assertEqual(gigs.fetch_genre_lastfm('Other','test'),'')
            tags['tag'] = [{'name':'favorites'}]
            self.assertEqual(gigs.fetch_genre_lastfm('Example','test'),'')


    def test_promoter_logo_is_not_a_poster(self):
        for name in ('metalogo1.png', 'logo-123.jpg', 'poster.png'):
            url = 'https://example.org/' + name
            html = f'<meta property="og:image" content="{url}">'
            with patch.object(requests,'get',return_value=Mock(status_code=200, text=html)):
                self.assertEqual(gigs.fetch_event_poster('https://example.org/gig'),
                                 url if name == 'poster.png' else '')

    def test_venue_aliases(self):
        day = datetime(2027, 1, 24)
        for a,b in [('Palacio Vistalegre Arena','Palacio Vistalegre'),
                    ('Sala Revirock','Revi Live'), ('Lab/Wagon','Wagon'),
                    ('Sala La Paqui (Antigua Sala But)','Sala But'),
                    ('sala Silikona; consumición incluida','Silikona')]:
            left = gigs.mk('The Ocean Collective y A.A. Williams', day, a)
            right = gigs.mk('The Ocean', day, b)
            self.assertEqual(len(gigs.dedup([left, right])), 1)

    def test_songkick_city_and_date(self):
        day = gigs.TODAY + timedelta(days=2)
        row = f"""<li class="event-listings-element"><time datetime="{day:%Y-%m-%d}"></time>
            <p class="artists"><a class="event-link" href="/concerts/4"><strong>Opeth</strong></a></p>
            <a class="venue-link">Sala</a><span class="city-name">Madrid, Spain</span></li>"""
        with patch.object(gigs, 'fetch', return_value=row+row.replace('Madrid','Lugo')):
            shows = gigs.scrape_songkick()
            self.assertEqual([x['artist'] for x in shows], ['Opeth'])
            self.assertEqual(shows[0]['date_obj'],day)

    def test_tour_rows_do_not_mix(self):
        html = """<h3 class="ct-headline">Amorphis + Insomnium</h3><div class="oxy-dynamic-list">
        <div>09/02/2027 - Barcelona - Sala Apolo</div>
        <div>10/02/2027 - Madrid - La Riviera <a href="https://example.org/">Entradas</a></div></div>"""
        with patch.object(gigs, 'fetch', return_value=html), patch.object(gigs, 'future', return_value=True):
            rows = gigs.scrape_tntradiorock()
            self.assertEqual([(x['date_obj'].day, x['venue'], x['buy_link']) for x in rows], [(10,'La Riviera','')])

    def test_distinct_shows_and_richer_duplicate(self):
        day = datetime(2027, 1, 24)
        rows = [gigs.mk('Conciertos Triple Aniversario de U.D.O.', day, 'sala Revi Live'),
                gigs.mk('UDO', day, 'Revi Live', price='35 €', source='MadnessLive'),
                gigs.mk('U.D.O.', day + timedelta(days=1), 'Revi Live'),
                gigs.mk('UDO', day, 'Otra sala'), gigs.mk('SHOW ME THE BODY', day, 'Nazca')]
        merged = gigs.dedup(rows)
        self.assertEqual(len(merged), 4)
        self.assertEqual(merged[0]['price'], '35 €')

    def test_non_madrid_before_dedup(self):
        day = datetime(2027, 1, 15)
        result = gigs.dedup([gigs.mk('Ignite', day, 'Barcelona'), gigs.mk('Ignite', day, 'Sala Nazca')])
        self.assertEqual(result[0]['venue'],'Sala Nazca')


class PhotosAndTopics(unittest.TestCase):
    def test_multiple_performers(self):
        self.assertEqual(gigs.primary_act("Vandenberg y Tabü"), "Vandenberg")
        self.assertEqual(gigs.primary_act("Example + Guests"), "Example")

    def test_poster_before_namesake(self):
        poster = "https://static.wixstatic.com/media/concert.jpg"
        gig = {"artist":"Example", "poster":poster}
        with patch.object(gigs, "fetch_artist_image_deezer") as service:
            gigs.enrich_images([gig], "")
            service.assert_not_called()
        self.assertEqual(gig["image_url"], poster)

    def test_avoid_ambiguous_municipal_photos(self):
        plan = dict(title="Café",venue="Museo",source="Ayuntamiento de Madrid")
        def loc(key):
            return f"<loc>https://www.hoymadrid.app/planes/{key}/</loc>"
        index = loc("cafe-museo")
        self.assertEqual(len(list(match_photos([plan],index))), 1)
        self.assertFalse(list(match_photos([plan],index + loc("cafe-museo-madrid"))))
        self.assertFalse(list(match_photos([plan],loc("cafe-teatro"))))

    def test_title_over_incidental_keywords(self):
        self.assertEqual(tp.score_event("Escena del Siglo de Oro", "Archivo digital", "Exposición")["label"], "Historia")


class Plans(unittest.TestCase):
    def setUp(self):
        self.scraper = EventScraper.__new__(EventScraper)

    def test_published_date_is_not_event_date(self):
        html = '<script type="application/ld+json">{"datePublished":"2026-03-04"}</script><time datetime="2026-03-04"></time>'
        self.assertEqual(self.scraper._extract_dates_from_soup(BeautifulSoup(html, 'lxml')), (None,None))

    def test_dates(self):
        self.assertEqual(self.scraper._extract_dates('del 20 de diciembre de 2026 al 6 de enero'), ('20/12/2026','06/01/2027'))
        today = datetime(2026,12,22,12)
        self.assertTrue(_is_within_window('10/12/2026','22/12/2026',today,today+timedelta(days=56)))

    def test_local_quality(self):
        for title in ('Share on WhatsApp', 'Más planes en pareja en Madrid', 'Consejos para ir con tu mascota'):
            self.assertTrue(is_junk_title(title))
        filt = EventFilter.__new__(EventFilter)
        filt.exclude_strict = {'spa', 'cata', 'musical'}
        self.assertTrue(filt._should_include_keywords({'titulo':'Espacio de arte catalán', '_relevance':4},4))
        self.assertFalse(filt._should_include_keywords({'titulo':'El musical de España', '_relevance':4},4))

    def test_city_venue_and_audience(self):
        row = {'@type':'Madrid/Exposiciones','dtstart':'2027-01-03','dtend':'2027-01-05',
               'link':'https://www.madrid.es/arte','event-location':'Museo','title':'Arte','free':1}
        events = self.scraper._municipal_events([row, dict(row, audience='Niños')])
        self.assertEqual(len(events),1)
        self.assertEqual(_serialize_event(events[0], 'new')['venue'], 'Museo')

    def test_retired_model_stops_immediately(self):
        with patch.dict(os.environ, GROQ_API_KEY='test'), patch.object(requests,'post',return_value=Mock(status_code=404)) as post:
            events = [{'titulo':'Exposición de fotografía'} for _ in range(3)]
            self.assertEqual(len(AIEnricher().enrich_events(events)),3)
            post.assert_called_once()


class LiveChecks(unittest.TestCase):
    def test_institution_alone_does_not_link_two_live_updates(self):
        story = {'que_paso':'El Congreso celebra el debate sobre impuestos y pensiones.',
                 'datos':['El Congreso votará otra propuesta sobre transporte público.',
                          'El debate sobre los impuestos se reanuda el próximo martes.']}
        actual = evidence.focus_live_update('https://example.org/live/updates', story)
        self.assertEqual(actual['datos'],story['datos'][1:])
        self.assertEqual(evidence.focus_live_update('https://example.org/story', story), story)

    def test_genre_requires_artist_infobox(self):
        page = """<title>Example (band) - Wikipedia</title>
          <table class="infobox"><tr><th>Members</th><td>Example</td></tr>
          <tr><th>Genres</th><td><a href="/genre">Thrash metal</a></td></tr></table>"""
        self.assertEqual(gigs.wikipedia_genres('Example',page),'Thrash metal')
        self.assertFalse(gigs.wikipedia_genres('Other',page))
        self.assertFalse(gigs.wikipedia_genres('Example',page.replace('Members','Tracks')))
