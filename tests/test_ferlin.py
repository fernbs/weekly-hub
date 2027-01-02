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
import news_editor as editor
import json
import concerts_scraper as gigs
import taste_profile as tp
from src.scraper import EventScraper
from src.filters import EventFilter, is_junk_title, _is_within_window
from src.ai_enricher import AIEnricher
from src.email_generator import _serialize_event, match_photos


class Coverage(unittest.TestCase):
    def test_prp_pages_stop_at_old_or_repeated_links(self):
        def feed(link, day):
            return Mock(content=f"""<rss version="2.0"><channel><item><link>https://www.theprp.com/{link}</link>
                <pubDate>{day} Jan 2027 02:40:00 GMT</pubDate></item></channel></rss>""".encode())
        src = dict(name="The PRP",url="https://www.theprp.com/feed")
        for end in (feed("two",1),feed("older",1)):
            with patch.object(requests, "get", side_effect=[feed("one",2),feed("two",2),end]) as get:
                rows = list(news.feed_entries(src,{},datetime(2027,1,2)))
                self.assertEqual(get.call_count,3)
                self.assertIn("paged=2",get.call_args_list[1].args[0])
                self.assertEqual(len({x.link for x in rows}),len(rows))

    def test_prp_survives_timeout_and_rollover(self):
        src = dict(name="The PRP",url="https://www.theprp.com/feed/")
        with patch.object(requests,'get',side_effect=[requests.Timeout(),Mock(content=b"<rss/>")]) as get:
            self.assertEqual(list(news.feed_entries(src,{},datetime(2027,1,1))),[])
            self.assertEqual(get.call_count,2)
        row = dict(url="https://www.theprp.com/2027/01/01/news/example/", title="New album",
                   source="The PRP", published="2027-01-01T04:30:00Z")
        current = {}
        news.restore_music_links(current,[row,dict(row,url="https://www.theprp.com.evil.test/2027/01/01/news/")])
        self.assertEqual(list(current),[row["url"]])
        self.assertEqual(current[row["url"]]["date"],datetime(2027,1,1,4,30))

    def test_rounds_skip_completed_stories_and_space_out_thin_retries(self):
        for number in range(1,8):
            final = number == 7
            self.assertFalse(news.should_retry(dict(status="complete",source="The PRP"),number,final))
            self.assertTrue(news.should_retry(dict(status="unavailable"),number,final))
            self.assertTrue(news.should_retry(dict(status="breve",source="The PRP"),number,final))
            self.assertEqual(news.should_retry(dict(status="thin input"),number,final),number%2==1)
            self.assertFalse(news.should_retry(dict(status="descartar"),number,final))

    def test_short_sources_cannot_be_padded(self):
        story = dict(title="Trenes",que_paso="Nuevos horarios.",lectura="Cambian los transbordos.",
                     conclusion="Las frecuencias aumentan a partir de junio.")
        self.assertTrue(editor.fits_source(story,100))
        self.assertFalse(editor.fits_source(story,45))

    def test_music_rejects_unmentioned_companies_and_promotion(self):
        story = ["A band releases two songs", "The songs are available through Red Horizon."]
        editor.check_music("La banda publicó los temas con Red Horizon.",story)
        with self.assertRaisesRegex(ValueError,"unsupported name"):
            editor.check_music("La empresa Blue Sea decidirá si amplía el catálogo.",story)
        with self.assertRaisesRegex(ValueError,"music wording"):
            editor.check_music("Los fans podrán disfrutar de la actuación.",story)

    def test_translated_places_need_source_evidence(self):
        story = ["A tour across East Germany and New Zealand."]
        editor.check_music("El grupo actuó en Alemania Oriental y Nueva Zelanda.", story)
        with self.assertRaisesRegex(ValueError,"unsupported name"):
            editor.check_music("El grupo actuó en Alemania Occidental.",story)
        with self.assertRaisesRegex(ValueError,"unsupported name"):
            editor.check_music("El grupo actuó en Nueva York.",story)

    def test_music_gets_two_editorial_decisions_even_after_a_timeout(self):
        models = [editor.providers.Model("test",str(i),0,1) for i in range(3)]
        with patch.object(editor.providers, "configured",return_value=models):
            desk = editor.Editor()
        with patch.object(desk,"send",side_effect=[None,{},{}]) as send, \
             patch.object(desk,"_accept",side_effect=["breve",{"conclusion":"Cierre."}]):
            result = desk.batch([(["Nuevo disco","Contenido musical "*20],"","The PRP")])
        self.assertEqual(send.call_count,3)
        self.assertEqual(result[0][0]["conclusion"],"Cierre.")

    def test_band_names_do_not_turn_music_coverage_into_gossip(self):
        for title in ("The Smashing Pumpkins played 1979 with My Chemical Romance’s Frank Iero",
                      "Royal Blood premiere new single", "A festival lineup with Royal Blood"):
            self.assertFalse(tp.is_news_noise(title, title, "The PRP"))
        self.assertTrue(tp.is_news_noise("Celebrity romance rumours", "", "The PRP"))
        self.assertTrue(tp.is_news_noise("Royal wedding on tour", "", "General"))
        self.assertTrue(tp.is_news_noise("Royal Blood tour promo code", "", "The PRP"))

    def test_agency_section_and_timestamp(self):
        src=next(x for x in news.SOURCES if x["name"]=="Europa Press Ciencia")
        page=BeautifulSoup("""
            <a href="/ciencia/lab/noticia-foto-20270101104505.html"><img></a>
            <a href="/ciencia/lab/noticia-foto-20270101104505.html">Nuevo hallazgo de investigadores</a>
            <a href="/ciencia/lab/noticia-foto-20270101104505.html?amp">Nuevo hallazgo de investigadores</a>
            <a href="/deportes/noticia-foto-20270101104505.html">La final del campeonato</a>
            <a href="https://otro.es/ciencia/noticia-foto-20270101104505.html">Fuera de la agencia original</a>
            ""","html.parser")
        entries=list(news.section_entries(src,page))
        self.assertEqual(len(entries),1)
        self.assertEqual(entries[0].published_parsed[:6],(2027,1,1,9,45,5))

    def test_incidental_keywords_and_ellipsis(self):
        for title,lead in [("Una cerveza desaparecida", "La famosa marca cambia su receta"),
                           ("Cómo cambió la industria","El torneo de tenis fue escenario del anuncio"),
                           ("Los datos… y su contexto", "Una celebridad habló del estudio")]:
            self.assertTrue(news.eligible_news(dict(url="https://elpais.com/economia/a",source="El País",
                                                    title=title,description=lead)))
        for title in ("La NBA celebra la final", "La boda de un famoso", "Nueva lotería", "El romance del verano"):
            self.assertTrue(tp.is_news_noise(title))
        self.assertTrue(tp.is_news_noise("Nuevas tarifas","Código descuento para tu compra"))
        self.assertFalse(news.same_story(dict(title="Science | The Universe | Episode 51"),
                                         dict(title="Science | The Universe | Episode 52")))

    def test_review_eligible_rejections_only_once_in_morning(self):
        row = dict(status="descartar",source="BBC Mundo",characters=1000)
        self.assertEqual([i for i in range(1,8) if news.should_retry(row,i,i==7)],[2])

    def test_recover_rotated_links_and_validate_public_feed_domain(self):
        row = dict(url="https://elpais.com/economia/a",title="Una nueva ley",status="breve",
                   source="El País",published="2027-01-02T03:00:00Z")
        current={}
        news.restore_missing(current,[row,dict(row,url="https://fake.example/a"),
                            dict(row,url="https://elpais.com/opinion/test")])
        self.assertEqual(list(current),[row["url"]])
        data=dict(source="The Guardian AI",title="Tech news",date="2025-01-01T04:30:00",
                  description="A research team announced a new result.",url="https://www.theguardian.com/tech/a")
        self.assertEqual(len(list(news.supplemental_entries(json.dumps([data]),datetime(2025,1,1)))),1)
        self.assertFalse(list(news.supplemental_entries(json.dumps([data]),datetime(2025,1,2))))
        data["url"]="https://www.theguardian.com@other.example/a"
        with self.assertRaises(ValueError):
            list(news.supplemental_entries(json.dumps([data]),datetime(2025,1,1)))

    def test_supplemental_section_must_match(self):
        data=dict(source="Europa Press Ciencia",title="Un avance importante",date="2025-01-01T04:30:00",
                  description="La investigación continúa.",url="https://www.europapress.es/ciencia/noticia-a.html")
        self.assertEqual(len(list(news.supplemental_entries(json.dumps([data]),datetime(2025,1,1)))),1)
        data["url"]="https://www.europapress.es/nacional/noticia-b.html"
        with self.assertRaises(ValueError):
            list(news.supplemental_entries(json.dumps([data]),datetime(2025,1,1)))

    def test_music_fairness_and_live_recordings(self):
        base = dict(title="Band announces tour after boxing injury",url="https://www.theprp.com/live-video/",source="The PRP")
        self.assertTrue(news.eligible_news(base))
        self.assertFalse(news.eligible_news(dict(base,source="General")))
        self.assertFalse(news.eligible_news(dict(base,title="Band promo code")))
        self.assertEqual(len(tp.filter_news([dict(base,url=str(i)) for i in range(150)])),150)
        body = [base["title"],"The concerts begin in Madrid."]
        self.assertEqual(evidence.focus(base["url"],body),body)
        self.assertEqual(len(news.remove_duplicates([base,dict(base,title=base["title"].replace("Band","Other"),url="other")])),2)
        others = [dict(source="Press",i=i) for i in range(160)]
        other = dict(source="Science")
        order = news.processing_order(others+[other,base])
        self.assertEqual(order[:3],[base,others[0],other])
        self.assertEqual(len(order),162)
        self.assertEqual(news.digest_order(others+[base])[3],base)


class News(unittest.TestCase):
    title = 'El plan de Groenlandia ante las amenazas de Trump'
    sentences = [
        'El primer ministro de Groenlandia preparó un plan de contingencia ante las amenazas de Trump.',
        'El Gobierno de Groenlandia estudió tres escenarios durante el mes de enero.',
        'Los responsables del plan informaron a 12 representantes locales.',
        'La revisión del plan de contingencia costará 25 millones de euros.',
    ]

    def setUp(self):
        self.source = ["Más viajeros en la línea del aeropuerto",
                       "La línea al aeropuerto transportó 80.000 viajeros en mayo, un 20% más que hace un año.",
                       "La demanda creció en hora punta, mientras que los viajes nocturnos apenas variaron.",
                       "El operador reforzará las salidas matinales a partir de junio."]
        self.fact = "La línea del aeropuerto llevó a 80.000 viajeros en mayo. La cifra subió un 20% interanual."
        self.reading = "El aumento se concentró en hora punta y apenas se notó en los trenes nocturnos."
        self.end = "En junio el operador añadirá salidas por la mañana."
        self.response = {"tipo":"noticia","prueba_cierre":"reforzará las salidas matinales a partir de junio", "hecho":{"texto":self.fact,"refs":[1]},
                         "lectura":{"texto":self.reading,"refs":[2]},
                         "cierre":{"texto":self.end,"refs":[3]}}
        self.item = dict(url="https://example.org/a",title=self.source[0],
                         description="\n".join(self.source[1:]),source="Medio")

    def test_three_distinct_parts_in_web_and_mail(self):
        model = Mock(status_code=200,json=lambda:{"choices":[{"message":{
            "content":json.dumps(self.response)}}]})
        with patch.dict(os.environ, GROQ_API_KEY="test",RSS_ONLY=""), \
             patch.object(news,'desk',editor.Editor()), patch.object(requests,'post',return_value=model), \
             patch.object(news,'fetch_article_content_and_image',return_value=('','')):
            s, _ = news.summarize_article(self.item)
        self.assertEqual(" ".join([s["que_paso"],*s["datos"]]), self.fact)
        self.assertEqual((s['lectura'],s['conclusion']),(self.reading,self.end))
        html = news.generate_email_html([dict(self.item, summary=s)],{"summarized":1})
        expected=["Qué ha pasado y los datos",self.fact,"Qué dicen esos datos",self.reading,"Conclusión",self.end]
        self.assertEqual([html.index(t) for t in expected],sorted(html.index(t) for t in expected))
        self.assertNotIn("Extracto del medio",html)

    def test_unjustified_numbers_percentages_and_roles(self):
        for bad in ("La cifra del aeropuerto creció un 80% el mes pasado.",
                    "El presidente del Gobierno anunció nuevas medidas para la línea del aeropuerto.",
                    "En la línea del aeropuerto viajaron 80.000% más personas en mayo.",
                    "El aeropuerto registró una reducción del -20% interanual."):
            self.response["hecho"]["texto"]=bad
            with self.assertRaises(ValueError):
                editor.validate(self.response,self.source)

    def test_preserve_office_at_the_time_without_special_cases(self):
        self.source[1] = "La presidenta de la entidad presentó el balance del aeropuerto."
        self.response['hecho']['texto'] = "La expresidenta de la entidad presentó el balance del aeropuerto."
        with self.assertRaisesRegex(ValueError,"role"):
            editor.validate(self.response,self.source)

    def test_references_are_local_to_each_claim(self):
        for ids in ([],[True],[77],[-1],[2],["1"]):
            self.response['hecho']['refs'] = ids
            with self.assertRaises(ValueError):
                editor.validate(self.response,self.source)

    def test_ending_cannot_recycle_the_same_figures(self):
        self.response['cierre'] = {'texto':'En mayo la línea transportó 80.000 pasajeros al aeropuerto.', 'refs':[1]}
        self.response['prueba_cierre']='transportó 80.000 viajeros en mayo'
        with self.assertRaisesRegex(ValueError,'repeated ending'):
            editor.validate(self.response, self.source)

    def test_reject_unsupported_endings(self):
        for quote in ("reforzará", "solo habrá trenes en días festivos"):
            self.response["prueba_cierre"]=quote
            with self.assertRaisesRegex(ValueError,"unsupported ending"):
                editor.validate(self.response,self.source)

    def test_no_invented_prediction(self):
        self.response["cierre"]["texto"]="La medida podría llevar a la desaparición del tren nocturno."
        with self.assertRaisesRegex(ValueError,"forecast"):
            editor.validate(self.response,self.source)

    def test_empty_repeated_or_meta_conclusion(self):
        for text in ("",self.reading,"La noticia recoge los datos del aeropuerto de mayo.",
                     "El artículo explica el crecimiento de los viajeros.",
                     "La información disponible no especifica la cifra final."):
            self.response['cierre']['texto']=text
            with self.assertRaises(ValueError):
                editor.validate(self.response,self.source)

    def test_metacommentary_ads_and_truncation(self):
        for text in ('El artículo describe los datos sobre el plan de Groenlandia.',
                     'The article contains the latest figures on hiring.',
                     'Suscríbete para conocer la respuesta de los líderes de Groenlandia.',
                     'Las autoridades locales de Groenlandia dijeron el pasado martes que…'):
            self.assertEqual(editor.passages(self.title,text),[self.title])

    def test_blocked_page_is_link_only_on_thin_evidence(self):
        item = {'title': self.title, 'url': 'https://example.org/a', 'description': self.sentences[0]}
        with patch.object(requests, 'get', side_effect=requests.HTTPError('403')) as get:
            s, _ = news.summarize_article(item)
            self.assertEqual((s['origin'],s['selection'],s['que_paso']), ('rss','link',''))
            get.assert_called_once()
            item['description'] = self.title
            self.assertIsNone(news.summarize_article(item)[0])

    def test_quota_or_malformed_json_does_not_make_fake_analysis(self):
        for status in (200, 400, 429, 503):
            with patch.dict(os.environ, GROQ_API_KEY='test',RSS_ONLY=''), \
                 patch.object(news,'desk',editor.Editor()),patch.object(editor.providers.time,'sleep'), \
                 patch.object(news,'fetch_article_content_and_image',return_value=('','')), \
                 patch.object(requests,'post',return_value=Mock(status_code=status,headers={},json=lambda:{})):
                s, _ = news.summarize_article(self.item)
                self.assertEqual(s['selection'],'link')
                self.assertFalse(s['lectura'] or s['conclusion'] or s['que_paso'])

    def test_opinion_and_promotional_urls(self):
        for section in ('opinion','shopping','promociones'):
            item = dict(self.item,url='https://example.org/'+section+'/a')
            with patch.object(news,'fetch_article_content_and_image') as fetch:
                self.assertIsNone(news.summarize_article(item)[0])
                fetch.assert_not_called()

    def test_mail_omits_links_when_briefings_are_available(self):
        full = dict(self.item,summary=editor.validate(self.response,self.source))
        link = dict(self.item,title='Un titular sin contexto',summary={'que_paso':''})
        html = news.generate_email_html([link,full],{})
        self.assertNotIn(link["title"],html)
        self.assertIn(self.end,html)
        fallback=news.generate_email_html([link],{})
        self.assertIn("Solo titulares",fallback)
        self.assertNotIn("Conclusión",fallback)

    def test_closed_quota_switches_provider_without_forwarding_key(self):
        quota = Mock(status_code=429,headers={"retry-after":"3600"},json=lambda:{})
        google = Mock(status_code=200,json=lambda:{"candidates":[{"content":{"parts":[
            {"text":json.dumps(self.response)}]}}]})
        with patch.dict(os.environ, {"GROQ_API_KEY":"one","GEMINI_API_KEY":"two"}, clear=True), \
             patch.object(requests,'post',side_effect=[quota,quota,quota,google,google]) as post, \
             patch.object(editor.providers.time,"sleep"):
            desk = editor.Editor()
            for _ in range(2):
                self.assertEqual(desk.write(self.source,"")["conclusion"],self.end)
            self.assertEqual(post.call_count,5)
            for args,kwargs in post.call_args_list[3:]:
                self.assertTrue(args[0].startswith("https://generativelanguage.googleapis.com/"))
                self.assertEqual(kwargs["headers"],{"x-goog-api-key":"two"})
                self.assertFalse(kwargs["allow_redirects"])

    def test_free_only_openrouter_and_no_api_keys(self):
        with patch.dict(os.environ, {},clear=True),patch.object(requests,"post") as post:
            self.assertIsNone(editor.Editor().write(self.source,""))
            post.assert_not_called()
            os.environ["OPENROUTER_API_KEY"]="test"
            post.return_value = Mock(status_code=200,json=lambda:{"choices":[{"message":{
                "content":json.dumps(self.response)}}]})
            self.assertEqual(editor.Editor().write(self.source,"")["conclusion"],self.end)
            payload = post.call_args.kwargs["json"]
            self.assertTrue(all(m.endswith(":free") or m=="openrouter/free" for m in payload["models"]))
            self.assertEqual(payload["reasoning"]["effort"],"none")
            self.assertEqual(payload["response_format"]["type"],"json_object")
            self.assertEqual(set(post.call_args.kwargs["json"]["provider"]["max_price"].values()),{0})

    def test_corrective_retry_and_distinct_conclusion(self):
        bad = dict(self.response,cierre={"texto":"El tiempo dirá si las medidas funcionan en junio.","refs":[3]})
        def answer(data):
            return Mock(status_code=200,json=lambda:{"choices":[{"message":{"content":json.dumps(data)}}]})
        with patch.dict(os.environ,{"GROQ_API_KEY":"test"},clear=True), \
             patch.object(requests,"post",side_effect=[answer(bad),answer(self.response)]) as post:
            desk = editor.Editor()
            self.assertEqual(desk.write(self.source,"")["conclusion"],self.end)
            self.assertIn("correccion",post.call_args.kwargs["json"]["messages"][1]["content"])
            self.assertEqual(desk.stats["recovered after rejection"],1)

    def test_ending_needs_context_and_novelty(self):
        for end in ("Luis Ruiz no ve realista una ruptura total con la empresa.",
                    "La sanción sigue vigente y la decisión permanece firme.",
                    "El tiempo dirá si la organización consigue sus objetivos."):
            with self.assertRaises(ValueError):
                editor.check_ending(end,"El organismo confirmó la sanción ayer.",end)
        editor.check_ending("Luis Ruiz cree que el plazo resulta insuficiente.",
                            "El director Luis Ruiz presentó el plan.", "El plazo resulta insuficiente.")
        with self.assertRaises(ValueError):
            editor.check_ending("Los viajeros esperarán en el aeropuerto.", "Los viajeros esperarán en el aeropuerto hasta mañana.", "")

    def test_structured_body_same_story_only(self):
        text = " ".join(self.sentences)
        def page(url):
            item = {"@type":"NewsArticle","url":url,"articleBody":text}
            return BeautifulSoup('<script type="application/ld+json">'+json.dumps({"@graph":[item]})+'</script>',"html.parser")
        self.assertEqual(news.structured_body(page(self.item["url"]),self.item["url"]),text)
        self.assertFalse(news.structured_body(page("https://example.org/b"),self.item["url"]))

    def test_daily_quota_backoff_and_time_limit(self):
        daily = Mock(status_code=429,headers={},json=lambda:{"error":{"details":[
            {"violations":[{"quotaId":"GenerateRequestsPerDayFreeTier"}]}]}})
        self.assertEqual(editor.providers.backoff(daily,1),float('inf'))
        with patch.dict(os.environ,{"GEMINI_API_KEY":"test","NEWS_BUDGET_SECONDS":"0"},clear=True), \
             patch.object(requests,"post") as post:
            self.assertIsNone(editor.Editor().write(self.source,""))
            post.assert_not_called()

    def test_backlog_keeps_order_and_does_not_repeat_downloads(self):
        quota = Mock(status_code=429,headers={"retry-after":"20"},json=lambda:{})
        answer = Mock(status_code=200,json=lambda:{"choices":[{"message":{
            "content":json.dumps(self.response)}}]})
        items = [self.item,dict(self.item,url="https://example.org/2",title="Más salidas hacia el aeropuerto")]
        clock = [0]
        def advance(duration):
            clock[0] += duration
        with patch.dict(os.environ, {"GROQ_API_KEY":"test"},clear=True), \
             patch.object(editor.providers.time,"monotonic",side_effect=lambda:clock[0]), \
             patch.object(news,'desk',editor.Editor()), patch.object(editor.providers.time,"sleep",side_effect=advance), \
             patch.object(news,'fetch_articles',return_value=(items,2)), \
             patch.object(news,'fetch_article_content_and_image',return_value=("","")) as get, \
             patch.object(requests,'post',side_effect=[quota,quota,quota,answer,answer]), \
             patch.object(news,'export_json') as export:
            news.main()
            self.assertEqual(news.desk.stats["recovered after cooldown"],2)
            self.assertEqual(get.call_count,2)
            self.assertEqual([x["url"] for x in export.call_args.args[0]], [a["url"] for a in items])

    def test_concurrent_assignments_isolate_articles(self):
        from threading import Barrier
        barrier = Barrier(2,timeout=3)
        def request(model, prompt, story, schema, timeout):
            barrier.wait()
            result = "breve" if story["publicado"]=="older" else "descartar"
            return Mock(status_code=200,json=lambda:{"choices":[{"message":{
                "content":json.dumps({"tipo":result})}}]})
        with patch.dict(os.environ, {"GROQ_API_KEY":"test"}, clear=True), \
             patch.object(editor.providers,"request",side_effect=request):
            result = editor.Editor().batch([(self.source,"newer"),(self.source,"older")])
            self.assertEqual([x[0] for x in result],["descartar","breve"])

    def test_reference_never_reuses_previous_copy(self):
        from tempfile import TemporaryDirectory
        old = dict(self.item, published="2026-12-22T09:00:00Z", language="es",
                   conclusion="Old", que_paso="Old", lectura="Old")
        with TemporaryDirectory() as folder:
            filename = Path(folder)/"items.json"
            filename.write_text(json.dumps({"generated":"2026-12-22T12:00:00+01:00",
                 "articles":[old,dict(old,url="https://invalid-origin.example/a")]}))
            items = news.review_candidates([dict(self.item,date=None,url="https://example.org/b")],
                                            filename,datetime(2026,12,22).date())
            self.assertEqual(len(items),2)
            self.assertFalse(any("conclusion" in x for x in items))
            with self.assertRaises(ValueError):
                news.review_candidates([],filename,datetime(2026,12,23).date())

    def test_optional_workers_api_bound_to_free_account_credentials(self):
        with patch.dict(os.environ, {"CLOUDFLARE_AI_TOKEN":"test","CLOUDFLARE_ACCOUNT_ID":"a"*32}, clear=True), \
             patch.object(requests,"post",return_value=Mock(status_code=200,json=lambda:{"choices":[{"message":{
                  "content":json.dumps(self.response)}}]})) as post:
            self.assertEqual(editor.Editor().write(self.source,"")["conclusion"],self.end)
            self.assertTrue(post.call_args.args[0].startswith("https://api.cloudflare.com/"))
            self.assertEqual(post.call_args.kwargs["json"]["response_format"]["json_schema"],editor.SCHEMA)
            os.environ["CLOUDFLARE_ACCOUNT_ID"]="invalid-url"
            self.assertFalse(editor.providers.configured())

    def test_router_content_and_truncation(self):
        model = editor.providers.Model("openrouter","openrouter/free",3,5)
        for content in [self.response, [{"type":"text","text":json.dumps(self.response)}],
                        "```json\n"+json.dumps(self.response)+"\n```"]:
            choice = {"message":{"content":content}}
            response = Mock(json=lambda:{"choices":[choice]})
            self.assertEqual(editor.providers.decode(model,response),self.response)
            choice["finish_reason"] = "length"
            with self.assertRaisesRegex(ValueError,"truncated"):
                editor.providers.decode(model,response)

    def test_automatic_recovery_only_retries_pending(self):
        import tempfile
        from contextlib import chdir
        with tempfile.TemporaryDirectory() as folder, chdir(folder):
            Path("data").mkdir()
            fixed = dict(self.item,conclusion="Already validated",que_paso=self.fact,lectura=self.reading)
            pending = dict(self.item,url="https://example.org/new",language="es")
            Path("news.json").write_text(json.dumps({"generated":datetime.now(news.ZoneInfo("Europe/Madrid")).isoformat(),
                                                    "articles":[fixed]}))
            Path("coverage.json").write_text(json.dumps([{"url":fixed["url"],"status":"complete"},
                                                        {"url":pending["url"],"status":"validation"}]))
            answer = Mock(status_code=200,json=lambda:{"choices":[{"message":{"content":json.dumps(self.response)}}]})
            with patch.dict(os.environ, {"OPENROUTER_API_KEY":"test","COVERAGE_PATH":"report.json"},clear=True), \
                 patch.object(editor.providers,'free_allowance',return_value=1), \
                 patch.object(news,'desk',editor.Editor()),patch.object(requests,'post',return_value=answer), \
                 patch.object(news,'fetch_article_content_and_image',return_value=("","")) as get:
                news.retry_pending([self.item,pending],folder)
                get.assert_called_once_with(pending['url'])
                stories=json.loads(Path("data/news.json").read_text())["articles"]
                self.assertEqual(stories[0],fixed)
                self.assertEqual(stories[1]["conclusion"],self.end)

    def test_morning_prioritizes_pending_then_recent_and_avoids_duplicates(self):
        import tempfile
        from contextlib import chdir
        with tempfile.TemporaryDirectory() as folder, chdir(folder):
            Path("data").mkdir()
            fixed = dict(self.item,conclusion=self.end,que_paso=self.fact,lectura=self.reading)
            pending = dict(self.item,url="https://example.org/2",title="Los horarios de la red",language="es")
            newest = dict(pending,url="https://example.org/3",title="Inversión en centros de salud",date=datetime(2026,1,1,5,45))
            old = dict(newest,url="https://example.org/4",title="Cambios en la tasa de desempleo",date=datetime(2026,1,1,3,10))
            duplicate = dict(newest,url="https://example.org/5",title=fixed["title"])
            Path("news.json").write_text(json.dumps({"generated":datetime.now(news.ZoneInfo("Europe/Madrid")).isoformat(),
                                                    "articles":[fixed]}))
            Path("coverage.json").write_text(json.dumps([dict(fixed,status="complete",published="2026-01-01T04:30:00Z"),
                                                        dict(pending,status="validation")]))
            def process(articles):
                Path("report.json").write_text(json.dumps([dict(url=x["url"],status="complete") for x in articles]))
                return [dict(x,published="2026-01-01T05:45:00Z",image_url="",summary=dict(
                    origin="rss",que_paso=self.fact,datos=[],lectura=self.reading,conclusion=self.end)) for x in articles]
            with patch.dict(os.environ, {"COVERAGE_PATH":"report.json","INCLUDE_FRESH":"true"},clear=True), \
                 patch.object(news,'desk',editor.Editor()), patch.object(news,'process_batch',side_effect=process) as run:
                news.retry_pending([newest,old,duplicate,pending,self.item],folder)
                run.assert_called_once_with([pending,newest])
            result=json.loads(Path("data/news.json").read_text())
            self.assertEqual([x["url"] for x in result["articles"]],[newest["url"],fixed["url"],pending["url"]])
            self.assertEqual(result["articles"][1],fixed)

    def test_allowance_probe_handles_zero_and_missing(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY":"test"},clear=True), \
             patch.object(requests,"get") as get:
            get.return_value.status_code=200
            get.return_value.json.return_value={"data":{"free_model_daily_requests":{"remaining":0}}}
            self.assertEqual(editor.providers.free_allowance(),0)
            get.return_value.json.return_value={"data":{}}
            self.assertIsNone(editor.providers.free_allowance())
            self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_proof_keeps_negations_and_signed_values(self):
        text = "La demanda no creció un 12,5 % en mayo, según el operador."
        self.assertTrue(editor.supported_quote(text.replace(", según", " según"),text))
        self.assertFalse(editor.supported_quote(text.replace("no ",""),text))
        self.assertFalse(editor.supported_quote(text.replace("12,5","-12,5"),text))
        self.assertFalse(editor.supported_quote(text.replace("12,5","12.5"),text))

    def test_body_language_independent_of_headline_and_proof(self):
        for key in ("hecho","lectura","cierre"):
            data = dict(self.response)
            data[key] = dict(data[key],texto="The operator will increase the number of departures in June.")
            with self.assertRaisesRegex(ValueError,"language"):
                editor.validate(data,self.source)
        editor.check_language("El estreno de The Lord of the Rings se celebrará en junio.")
        editor.check_language("La plataforma de vídeo ha presentado una nueva herramienta.")
        editor.check_language("Llegarán trenes adicionales durante junio.")

    def test_music_reaches_email_even_if_oldest(self):
        story = dict(self.item, summary=dict(que_paso=self.fact,lectura=self.reading,conclusion=self.end))
        music = dict(story,source="The PRP",title="Metal music news")
        html = news.generate_email_html([story]*100+[music],{})
        self.assertNotIn('#news/theprp',html)
        self.assertIn('#news',html)
        self.assertIn('Metal music news',html)
        self.assertLess(len(html.encode()),102400)

    def test_restated_decision_is_not_a_consequence(self):
        with self.assertRaisesRegex(ValueError,"repeated ending"):
            editor.check_ending("La Sala de lo Penal ratifica la condena por fraude.",
                                "La Sala de lo Penal ha confirmado la condena por fraude fiscal.", "")
        editor.check_ending("La Sala de lo Penal permite presentar un recurso en mayo.",
                            "La Sala de lo Penal ha confirmado la condena por fraude fiscal.", "")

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

    def test_distinct_sessions_and_city_films(self):
        from src.normalizer import EventNormalizer
        from src.deduplicator import EventDeduplicator
        row = {'@type':'Madrid/ProgramacionDestacadaAgendaCultura','dtstart':'2040-01-03 17:00:00',
               'dtend':'2040-01-03','link':'https://www.madrid.es/film',
               'event-location':'Cineteca Madrid','title':'Cine de invierno'}
        rows = [row,dict(row,dtstart='2040-01-03 19:00:00'),
                dict(row,dtstart='2040-01-04',dtend='2040-01-04'),row]
        events = EventNormalizer().normalize_events(self.scraper._municipal_events(rows))
        dedup = EventDeduplicator.__new__(EventDeduplicator)
        dedup.history = {}
        kept = dedup.deduplicate(events)
        self.assertEqual(len(kept),3)
        self.assertEqual(kept[0]['categoria'],'Cine')
        self.assertEqual(_serialize_event(kept[1],'new')['time'],'19:00')
        self.assertGreaterEqual(tp.score_event('Visita guiada a un jardín')['score'],tp.PLAN_MIN_SCORE)

    def test_outage_only_restores_recent_unexpired_plans(self):
        from src.deduplicator import EventDeduplicator
        d = EventDeduplicator.__new__(EventDeduplicator)
        now = datetime.fromisoformat("2027-01-01T10:00:00+01:00")
        item = dict(url_fuente="city",fecha_fin="03/01/2027",_extracted_at=now.isoformat())
        d.history = {1:item,2:dict(item,fecha_fin="31/12/2026"),3:dict(item,url_fuente="other"),
                     4:dict(item,_extracted_at=(now-timedelta(days=3)).isoformat())}
        self.assertEqual(list(d.recent_fallback([{"url":"city"}],now)),[item])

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
        story = ["El Congreso celebra el debate sobre impuestos y pensiones.",
                 "El Congreso votará otra propuesta sobre transporte público.",
                 "El debate sobre los impuestos se reanuda el próximo martes."]
        actual = evidence.focus("https://example.org/live/updates", story)
        self.assertEqual(actual,[story[0],story[2]])
        self.assertEqual(evidence.focus("https://example.org/story",story),story)

    def test_genre_requires_artist_infobox(self):
        page = """<title>Example (band) - Wikipedia</title>
          <table class="infobox"><tr><th>Members</th><td>Example</td></tr>
          <tr><th>Genres</th><td><a href="/genre">Thrash metal</a></td></tr></table>"""
        self.assertEqual(gigs.wikipedia_genres('Example',page),'Thrash metal')
        self.assertFalse(gigs.wikipedia_genres('Other',page))
        self.assertFalse(gigs.wikipedia_genres('Example',page.replace('Members','Tracks')))
