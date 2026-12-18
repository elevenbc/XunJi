"""Offline regression tests for the city knowledge base and planner candidate search."""

import json
import os
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app import config
from app.api import main
from app.api.routes import trip
from app.models.schemas import POIInfo, SourceReference
from app.services import knowledge_ingestion as ingestion, xhs_service as xhs
from app.services.llm_service import AnthropicLLM, DirectOpenAILLM
from app.storage.database import connect
from app.storage.knowledge_repository import KnowledgeRepository, make_poi_key
from test_domestic_planning import temporary_storage


LOCATION = {"longitude": 116.4, "latitude": 39.9}
SOURCE = {"kind": "xhs", "url": "https://www.xiaohongshu.com/explore/abc",
          "title": "游记", "fetched_at": "2026-01-02T03:04:05+00:00"}
GUIDE = {"city": "北京", "content": "上午去故宫，下午逛景山。"}
EXTRACTED = {"pois": [{"name": "故宫", "duration": 240, "category": "博物馆", "tags": ["历史"],
                       "reservation_required": True, "reservation_tips": "提前预约",
                       "sources": [{"url": "https://fake.invalid"}]},
                      {"name": "景山", "summary": "看日落"}],
             "paired_routes": [["景山", "故宫"], ["故宫", "故宫"], ["故宫", "虚构"]]}


class IsolatedCase(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(temporary_storage())
        self.path = root / "db" / "app.db"
        self.enterContext(patch.dict(os.environ, APP_DB_PATH=str(self.path)))
        self.enterContext(patch.object(config, "_RUNTIME_SETTINGS_FILE", root / "runtime_settings.json"))
        self.repo = KnowledgeRepository(self.path)


class RepositoryTests(IsolatedCase):
    def test_schema_indexes_and_note_upsert(self):
        self.repo.upsert_note({"city": "北京市", "note_id": "n", "text": "旧"})
        self.assertEqual(KnowledgeRepository().upsert_note({"city": "北京", "note_id": "n", "raw_text": "新"}), "n")
        self.assertEqual([n["raw_text"] for n in self.repo.list_notes("北京")], ["新"])
        with connect(self.path) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"trip_tasks", "knowledge_pois", "knowledge_notes", "knowledge_edges",
                             "xhs_search_cache"} <= tables)
            for table in ("knowledge_pois", "knowledge_notes", "knowledge_edges"):
                self.assertTrue(any(row[2] == "city" for row in db.execute(f"PRAGMA index_info({table}_city)")))
        city = self.repo.list_cities_summary()[0]
        self.assertEqual((city["poi_count"], city["note_count"], city["edge_count"]), (0, 1, 0))

    def test_merge_nonempty_fields_sources_and_exact_tag_filter_before_limit(self):
        first = self.repo.upsert_poi({"city": " 北京市 ", "name": " 故宫 ", "tags": ["历史", "建筑"],
                                      "sources": [SOURCE], "zone": "东城", "address": "景山前街",
                                      "category": "博物馆", "pitfalls": "周一闭馆", "reservation_required": True,
                                      "reservation_tips": "预约", "recommended_duration": 180, **LOCATION})
        self.assertEqual(first["poi_key"], make_poi_key("北京", "故宫"))
        second = self.repo.upsert_poi({"city": "北京", "name": "故宫", "tags": ["建筑", "文化"],
                                       "sources": [{**SOURCE, "fetched_at": "later"}, {**SOURCE, "title": "另一篇"}],
                                       "longitude": None, "latitude": "", "zone": " ", "address": "",
                                       "pitfalls": "", "reservation_required": False, "reservation_tips": ""})
        for key in ("longitude", "latitude", "address", "zone", "category", "recommended_duration",
                    "reservation_required", "reservation_tips", "pitfalls"):
            self.assertEqual(first[key], second[key], key)
        self.assertEqual(second["mention_count"], 2)
        self.assertEqual(second["tags"], ["历史", "建筑", "文化"])
        self.assertEqual(len(second["sources"]), 2)
        other = self.repo.upsert_poi({"city": "北京", "name": "景山", "tags": ["历史建筑"]})
        self.assertEqual(self.repo.list_pois("北京", limit=1), [second])
        self.assertEqual(self.repo.list_pois("北京", category="景点", tag="历史建筑", limit=1), [other])
        self.assertEqual(self.repo.list_pois("北京", tag="历史"), [second])
        self.assertEqual(self.repo.list_pois("上海"), [])

    def test_concurrent_writers_preserve_all_tags_and_mentions(self):
        def write(i):
            self.repo.upsert_poi({"city": "北京", "name": "故宫", "tags": [str(i)]})
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(write, range(10)))
        poi, = self.repo.list_pois("北京")
        self.assertEqual(poi["mention_count"], 10)
        self.assertEqual(len(poi["tags"]), 10)

    def test_symmetric_edges_and_cascading_delete(self):
        a, b, c = [self.repo.upsert_poi({"city": "北京", "name": name})["poi_key"] for name in "ABC"]
        for relation in ("PAIRED_WITH", "NEAR_BY"):
            self.repo.upsert_edge("北京", b, a, relation, metadata={"test": 1}, evidence_note_id="n")
            self.repo.upsert_edge("北京", a, b, relation, weight_delta=2.5)
            edge, = self.repo.list_edges("北京", relation)
            self.assertEqual((edge["source_poi_key"], edge["target_poi_key"], edge["weight"]), (a, b, 3.5))
            self.assertEqual((edge["metadata"], edge["evidence_note_id"]), ({"test": 1}, "n"))
        for src, dst in ((b, c), (c, b), (a, c)):
            self.repo.upsert_edge("北京", src, dst, "NEXT")
        self.assertEqual(len(self.repo.list_edges("北京", "NEXT")), 3)
        self.repo.set_search_cache("北京", "游玩", "B", {})
        self.assertTrue(self.repo.delete_poi(b))
        self.assertFalse(self.repo.delete_poi(b))
        edge, = self.repo.list_edges("北京")
        self.assertEqual((edge["source_poi_key"], edge["target_poi_key"]), (a, c))
        self.assertIsNone(self.repo.get_search_cache("北京", "游玩"))

    def test_cache_ttl_and_replacement(self):
        self.repo.set_search_cache("北京", "游玩", "第一版", {"故宫": {"sources": [SOURCE]}})
        hit = self.repo.get_search_cache("北京市", " 游玩 ")
        self.assertEqual(hit["evidence"]["故宫"]["sources"], [SOURCE])
        expires = datetime.fromisoformat(hit["expires_at"])
        self.assertEqual(expires - datetime.fromisoformat(hit["fetched_at"]), timedelta(days=14))
        self.assertIsNone(self.repo.get_search_cache("北京", "游玩", now=expires))
        self.assertIsNone(self.repo.get_search_cache("北京", "游玩", now=expires.replace(tzinfo=None)))
        self.assertIsNone(self.repo.get_search_cache("上海", "游玩"))
        self.assertIsNone(self.repo.get_search_cache("北京", "美食"))
        self.repo.set_search_cache("北京", "游玩", "第二版", {}, ttl_days=1)
        self.assertEqual(self.repo.get_search_cache("北京", "游玩")["response_text"], "第二版")


class OfflineServices(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.llm = Mock(spec=["invoke"])
        self.llm.invoke.return_value = json.dumps(EXTRACTED, ensure_ascii=False)
        self.enterContext(patch.object(ingestion, "get_llm", return_value=self.llm))
        self.geo = self.enterContext(patch.object(ingestion, "geocode_unified", return_value=LOCATION))
        self.client_factory = self.enterContext(patch.object(xhs, "get_xhs_client"))
        self.client = self.client_factory.return_value
        self.ssr = self.enterContext(patch.object(xhs, "get_note_detail_ssr", return_value={}))
        self.amap = self.enterContext(patch.object(xhs, "get_amap_service")).return_value
        self.amap.search_poi.return_value = [POIInfo(id="123", name="天坛", location=LOCATION,
                                                    type="风景名胜", address="东城区")]
        self.settings = self.enterContext(patch.object(xhs, "get_settings")).return_value
        self.settings.xhs_cookie = "offline"


class IngestionTests(OfflineServices):
    def test_public_invoke_with_both_provider_adapters(self):
        notes = [{"note_id": "a", "text": GUIDE["content"], **SOURCE}]
        content = json.dumps(EXTRACTED)
        with patch("app.services.llm_service.OpenAI") as openai, patch("app.services.llm_service.Anthropic") as anthropic, \
                patch("app.services.llm_service.AsyncOpenAI"), patch("app.services.llm_service.AsyncAnthropic"):
            completion = openai.return_value.chat.completions.create
            completion.return_value.choices = [SimpleNamespace(message=SimpleNamespace(content=content))]
            messages = anthropic.return_value.messages.create
            messages.return_value.content = [SimpleNamespace(text=content)]
            for provider in (DirectOpenAILLM, AnthropicLLM):
                with self.subTest(provider=provider.provider):
                    llm = provider("model", "offline", "https://offline.invalid", 1)
                    pois, pairs = ingestion.extract_knowledge_from_notes("北京", notes, llm=llm)
                    self.assertEqual([p["name"] for p in pois], ["故宫", "景山"])
                    self.assertEqual(len(pairs), 1)
            completion.assert_called_once()
            messages.assert_called_once()
            self.assertIn("system", messages.call_args.kwargs)

    def test_verified_sources_only_fenced_array_and_failed_geocoding(self):
        note = {**SOURCE, "source_kind": "xhs", "text": "故宫", "note_id": "abc"}
        self.llm.invoke.return_value = "```json\n" + json.dumps(
            [*EXTRACTED["pois"], {"name": "", "duration": "x"}, None]) + "\n```"
        self.geo.side_effect = TimeoutError
        pois, pairs = ingestion.extract_knowledge_from_notes("北京", [note], llm=self.llm)
        self.llm.invoke.assert_called_once()
        self.assertEqual(len(pois), 2)
        self.assertEqual(pois[0]["sources"], [SOURCE])
        self.assertEqual(pois[1]["sources"], [])
        self.assertNotIn("fake.invalid", json.dumps(pois))
        self.assertNotIn("longitude", pois[0])
        self.assertEqual(pairs, [])

    def test_routes_and_bounded_cooccurrence(self):
        names = [f"公园{i:02d}" for i in range(20)]
        notes = [{"note_id": "a", "text": "、".join(names), **SOURCE}]
        data = {"pois": [{"name": n} for n in names],
                "paired_routes": [[names[1], names[0]], [names[0], names[19]], [names[0], "无效"]]}
        self.llm.invoke.return_value = json.dumps(data)
        result = ingestion.ingest_notes_into_kb("北京", notes, repository=self.repo, geocoder=self.geo)
        self.assertEqual(result["edges_saved"], 16)
        edges = self.repo.list_edges("北京", "PAIRED_WITH")
        self.assertTrue(all(e["weight"] == 1 and e["evidence_note_id"] == "a" for e in edges))
        self.assertIn(make_poi_key("北京", names[-1]), {e["target_poi_key"] for e in edges})

    def test_import_idempotency_and_kinds(self):
        result = ingestion.import_user_guide(**GUIDE, repository=self.repo, llm=self.llm, geocoder=self.geo)
        again = ingestion.import_user_guide(**GUIDE, repository=self.repo)
        self.llm.invoke.assert_called_once()
        self.assertEqual(again["notes_saved"], 0)
        note, = self.repo.list_notes("北京")
        self.assertRegex(note["note_id"], r"^import:[0-9a-f]{12}$")
        self.assertEqual(note["raw_text"], GUIDE["content"])
        self.assertEqual(result["pois_saved"], 2)
        self.assertEqual(result["evidence"]["故宫"]["location"], LOCATION)
        self.assertEqual(result["pois"][0]["recommended_duration"], 240)
        self.assertEqual(self.repo.list_edges("北京")[0]["weight"], 1)
        for poi in self.repo.list_pois("北京"):
            self.assertEqual(poi["mention_count"], 1)
            self.assertEqual(SourceReference.model_validate(poi["sources"][0]).kind, "note")
        for url, kind in (("https://xhslink.com/n", "xhs"), (SOURCE["url"], "xhs"),
                          ("https://other.invalid/xiaohongshu.com", "note")):
            saved = ingestion.import_user_guide(**GUIDE, repository=self.repo, url=url)
            self.assertEqual(saved["pois"][0]["sources"][-1]["kind"], kind)

    def test_validation_and_invalid_model_response_allow_retry(self):
        for city, content in ((" ", "正文"), ("北京", "\n ")):
            with self.assertRaises(ValueError):
                ingestion.import_user_guide(city, content, repository=self.repo)
        self.llm.invoke.assert_not_called()
        self.llm.invoke.return_value = '{"pois":['
        with self.assertRaises(ingestion.ExtractionError):
            ingestion.import_user_guide(**GUIDE, repository=self.repo)
        self.assertEqual(self.repo.list_notes("北京"), [])
        self.assertEqual(self.repo.list_pois("北京"), [])

    def test_failed_batch_rolls_back(self):
        with connect(self.path) as db:
            db.execute("""CREATE TRIGGER fail BEFORE INSERT ON knowledge_edges
                          BEGIN SELECT RAISE(ABORT, 'offline'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            ingestion.import_user_guide(**GUIDE, repository=self.repo)
        self.assertEqual(self.repo.list_cities_summary(), [])


class NativeClientTests(unittest.TestCase):
    def test_auth_codes_and_messages_on_search_and_detail(self):
        client = xhs.XhsNativeClient("a1=offline-secret")
        self.addCleanup(client._session.close)
        self.enterContext(patch.object(xhs, "generate_request_params", return_value=({}, {}, "{}")))
        response = self.enterContext(patch.object(client._session, "post")).return_value
        response.status_code = 200
        for code, msg in [(-100, "登录已过期"), ("-100", ""), (300011, ""), ("300012", ""),
                          ("401", ""), (500, "COOKIE 认证失败")]:
            response.json.return_value = {"success": False, "code": code, "msg": msg}
            for operation in (client.search_notes, client.get_note_detail):
                with self.subTest(code=code, method=operation.__name__), self.assertRaises(
                        xhs.XHSCookieExpiredError) as raised:
                    operation("abc")
                self.assertIn(f"code={code}", str(raised.exception))
                self.assertIn("设置", str(raised.exception))
        response.json.return_value = {"success": False, "code": 503, "msg": "服务繁忙 offline-secret"}
        with self.assertRaisesRegex(xhs.XHSFetchError, "503.*服务繁忙") as failure:
            client.search_notes("abc")
        self.assertNotIn("offline-secret", str(failure.exception))


class SearchTests(OfflineServices):
    def search(self):
        self.evidence = {"stale": {}}
        return xhs.search_xhs_attractions("北京", "历史", "zh", self.evidence, repository=self.repo)

    def seed_local(self):
        self.repo.upsert_poi({"city": "北京", "name": "颐和园", "sources": [SOURCE], **LOCATION})

    def seed_client(self):
        self.client.search_notes.return_value = {"data": {"items": [
            {"model_type": "note", "id": "abc", "note_card": {"display_title": SOURCE["title"]}}]}}
        self.client.get_note_detail.return_value = {"data": {"items": [
            {"note_card": {"desc": GUIDE["content"]}}]}}

    def test_cached_text_and_new_local_pois_skip_network(self):
        ref = {"name_zh": "故宫", "location": None, "sources": [SOURCE]}
        self.repo.set_search_cache("北京", "历史", "缓存中的故宫", {"故宫": ref})
        self.seed_local()
        text = self.search()
        self.assertIn("缓存中的故宫", text)
        self.assertIn("颐和园", text)
        self.assertEqual(set(self.evidence), {"故宫", "颐和园"})
        self.assertEqual(self.evidence["故宫"], ref)
        self.assertEqual(self.evidence["颐和园"]["location"], LOCATION)
        self.client_factory.assert_not_called()
        self.llm.invoke.assert_not_called()
        self.amap.search_poi.assert_not_called()

    def test_live_then_cached_without_duplicate_candidates(self):
        self.seed_client()
        text = self.search()
        self.assertEqual({json.loads(line)["name"] for line in text.splitlines()}, {"故宫", "景山"})
        self.assertEqual(self.evidence["故宫"]["sources"][0]["url"], SOURCE["url"])
        note, = self.repo.list_notes("北京")
        self.assertEqual((note["keywords"], note["source_kind"]), ("历史", "xhs"))
        self.assertIn(GUIDE["content"], note["raw_text"])
        self.assertEqual(len(self.repo.list_pois("北京")), 2)
        edge, = self.repo.list_edges("北京")
        self.assertEqual((edge["weight"], edge["evidence_note_id"]), (1.0, "abc"))
        cache = self.repo.get_search_cache("北京", "历史")
        self.assertEqual((cache["response_text"], cache["evidence"]), (text, self.evidence))
        self.assertEqual(self.search(), text)
        self.client.search_notes.assert_called_once()
        self.llm.invoke.assert_called_once()
        self.amap.search_poi.assert_not_called()

    def test_no_cookie_local_then_amap(self):
        self.settings.xhs_cookie = " "
        self.seed_local()
        self.assertIn("颐和园", self.search())
        self.amap.search_poi.assert_not_called()
        self.assertEqual(self.evidence["颐和园"]["sources"], [SOURCE])
        self.repo.delete_poi(make_poi_key("北京", "颐和园"))
        self.assertEqual(json.loads(self.search())["address"], "东城区")
        self.amap.search_poi.assert_called_once_with("历史 景点", "北京")
        source = SourceReference.model_validate(self.evidence["天坛"]["sources"][0])
        self.assertEqual((source.kind, source.url), ("amap", "https://www.amap.com/detail/123"))
        self.assertEqual(self.evidence["天坛"]["location"], LOCATION)
        self.client_factory.assert_not_called()
        self.llm.invoke.assert_not_called()

    def test_import_refreshes_overlapping_cached_coordinates_and_tips(self):
        self.seed_client()
        self.search()
        self.geo.return_value = {**LOCATION, "longitude": 116.39}
        self.llm.invoke.return_value = json.dumps([{"name": "故宫", "reservation_tips": "需实名预约"}])
        ingestion.import_user_guide(**GUIDE, repository=self.repo)
        lines = [json.loads(line) for line in self.search().splitlines()]
        palace, = [row for row in lines if row["name"] == "故宫"]
        self.assertEqual(palace["reservation_tips"], "需实名预约")
        self.assertEqual(palace["location"], self.geo.return_value)
        self.assertEqual(palace["location"], self.evidence["故宫"]["location"])
        self.assertEqual([s["kind"] for s in self.evidence["故宫"]["sources"]], ["xhs", "note"])
        self.client.search_notes.assert_called_once()

    def test_fetch_failure_falls_back_to_amap_or_local(self):
        self.client.search_notes.side_effect = xhs.XHSFetchError()
        self.assertIn("天坛", self.search())
        self.seed_local()
        self.assertIn("颐和园", self.search())
        self.amap.search_poi.assert_called_once()
        self.assertIsNone(self.repo.get_search_cache("北京", "历史"))

    def test_expired_cookie_uses_local_or_raises_even_during_detail_fetch(self):
        self.seed_client()
        self.client.get_note_detail.side_effect = xhs.XHSCookieExpiredError()
        with self.assertRaises(xhs.XHSCookieExpiredError):
            self.search()
        self.seed_local()
        self.client.search_notes.side_effect = xhs.XHSCookieExpiredError()
        self.assertIn("颐和园", self.search())
        self.assertEqual(set(self.evidence), {"颐和园"})
        self.amap.search_poi.assert_not_called()
        self.ssr.assert_not_called()

    def test_fallback_notices_and_preview_ssr_limit(self):
        evidence = xhs.CityEvidence()
        self.client.search_notes.side_effect = xhs.XHSFetchError("code=502")
        xhs.search_xhs_attractions("北京", "历史", evidence=evidence, repository=self.repo)
        self.assertIn("高德", evidence.notice)
        self.seed_local()
        self.client.search_notes.side_effect = xhs.XHSCookieExpiredError("code=-100")
        xhs.search_xhs_attractions("北京", "历史", evidence=evidence, repository=self.repo)
        self.assertIn("本地知识库", evidence.notice)
        self.client.search_notes.side_effect = None
        self.client.search_notes.return_value = {"data": {"items": [
            {"model_type": "ad"}, *[{"id": str(i), "model_type": "note"} for i in range(13)]]}}
        self.client.get_note_detail.side_effect = TimeoutError()
        self.ssr.return_value = {"title": "游记", "desc": "故宫" * 100}
        items = xhs.preview_xhs_notes("北京", limit=22)
        self.assertEqual((len(items), self.ssr.call_count, len(items[0]["excerpt"])), (12, 12, 180))
        self.assertEqual(len(xhs.preview_xhs_notes("北京", limit=0)), 1)

    def test_photo_expiry_reports_code_and_cookie_update_allows_retry(self):
        self.client.search_notes.side_effect = xhs.XHSCookieExpiredError("code=-100: 登录已过期")
        self.addCleanup(xhs.clear_xhs_photo_cache)
        with patch.object(xhs.logger, "warning") as warning:
            self.assertEqual(xhs.get_xhs_photo_sync("offline"), "")
            self.assertIn("code=-100", str(warning.call_args))
        self.ssr.assert_not_called()
        self.seed_client()
        self.client.search_notes.side_effect = None
        self.ssr.return_value = {"imageList": [{"urlDefault": "https://example.invalid/photo"}]}
        xhs.clear_xhs_photo_cache()
        self.assertEqual(xhs.get_xhs_photo_sync("offline"), "https://example.invalid/photo")

    def test_failed_extraction_does_not_cache_error(self):
        self.seed_client()
        self.llm.invoke.return_value = "无效输出"
        self.assertIn("天坛", self.search())
        self.assertIsNone(self.repo.get_search_cache("北京", "历史"))
        self.assertEqual(self.repo.list_cities_summary(), [])


class KnowledgeApiTests(OfflineServices):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(trip, "task_manager"))
        self.http = self.enterContext(TestClient(main.app))

    def test_cookie_check_always_returns_200(self):
        url = "/api/settings/test-xhs"
        result = self.http.post(url)
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json()["valid"])
        self.client.search_notes.assert_called_once_with(keyword="旅游攻略", page_size=1)
        for error, reason in [(xhs.XHSCookieExpiredError("登录已过期"), "expired"),
                              (TimeoutError("private"), "error")]:
            self.client.search_notes.side_effect = error
            result = self.http.post(url)
            self.assertEqual(result.status_code, 200)
            self.assertFalse(result.json()["valid"])
            self.assertEqual(result.json()["reason"], reason)
            self.assertNotIn("private", result.text)
        self.settings.xhs_cookie = " "
        self.assertEqual(self.http.post(url).json()["reason"], "unconfigured")

    def test_preview_then_only_ingest_selected_notes(self):
        self.client.search_notes.return_value = {"data": {"items": [
            {"model_type": "note", "id": key, "note_card": {"display_title": key, "user": {"nickname": "旅行者"},
             "interact_info": {"liked_count": "88"}}} for key in ("abc", "ignored")]}}
        self.client.get_note_detail.return_value = {"data": {"items": [{"note_card": {"desc": GUIDE["content"]}}]}}
        query = {"city": " 北京市 ", "keywords": "历史"}
        url = "/api/knowledge/xhs/search"
        result = self.http.post(url, json=query)
        self.assertEqual(result.status_code, 200, result.text)
        self.client.search_notes.assert_called_once_with(keyword="北京 历史 旅游 攻略")
        self.assertEqual(result.json()["city"], "北京")
        selected, ignored = result.json()["items"]
        self.assertEqual((selected["author"], selected["likes"], selected["already_imported"]), ("旅行者", "88", False))
        self.assertEqual(self.repo.list_notes("北京"), [])
        self.assertEqual(self.repo.list_pois("北京"), [])
        self.llm.invoke.assert_not_called()
        self.geo.assert_not_called()
        self.repo.set_search_cache("北京", "景点", "stale", {})
        ingest = "/api/knowledge/xhs/ingest"
        self.assertEqual(self.http.post(ingest, json={**query, "notes": []}).status_code, 422)
        result = self.http.post(ingest, json={**query, "notes": [selected]}).json()
        self.assertEqual((result["notes_saved"], result["pois_saved"], result["edges_saved"]), (1, 2, 1))
        self.assertEqual([n["note_id"] for n in self.repo.list_notes("北京")], ["abc"])
        self.assertFalse(self.repo.has_note(ignored["note_id"]))
        self.assertNotIn("ignored", self.llm.invoke.call_args.args[0][1]["content"])
        self.assertEqual(self.repo.list_edges("北京")[0]["evidence_note_id"], "abc")
        self.assertEqual(self.repo.list_pois("北京")[0]["sources"][0]["url"], selected["url"])
        self.assertIsNone(self.repo.get_search_cache("北京", "景点"))
        items = self.http.post(url, json=query).json()["items"]
        self.assertEqual([item["already_imported"] for item in items], [True, False])

    def test_search_auth_and_upstream_failures(self):
        for exc, status, message in [(xhs.XHSCookieExpiredError("登录已过期"), 401, "设置"),
                                     (xhs.XHSFetchError("服务繁忙"), 502, "服务繁忙")]:
            self.client.search_notes.side_effect = exc
            result = self.http.post("/api/knowledge/xhs/search", json={"city": "西安"})
            self.assertEqual(result.status_code, status)
            self.assertIn(message, result.json()["detail"])
        self.assertEqual(self.repo.list_cities_summary(), [])

    def test_import_list_detail_filter_delete(self):
        response = self.http.post("/api/knowledge/import", json=GUIDE)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertTrue(result["success"])
        self.assertEqual((result["notes_saved"], result["pois_saved"], result["edges_saved"]), (1, 2, 1))
        self.assertNotIn("evidence", result)
        summary, = self.http.get("/api/knowledge/cities").json()["items"]
        self.assertTrue(summary.pop("last_updated"))
        self.assertEqual(summary, {"city": "北京", "poi_count": 2, "note_count": 1, "edge_count": 1})
        path = "/api/knowledge/cities/北京"
        detail = self.http.get(path, params={"category": "博物馆", "tag": "历史", "limit": 1}).json()
        self.assertEqual(detail["notes"][0]["title"], "用户导入攻略")
        self.assertEqual(detail["edges"][0]["relation"], "PAIRED_WITH")
        poi, = detail["pois"]
        self.assertEqual(poi["name"], "故宫")
        delete = "/api/knowledge/pois/" + poi["poi_key"]
        self.assertEqual(self.http.delete(delete).json(), {"success": True, "deleted": poi["poi_key"]})
        self.assertEqual(self.http.delete(delete).status_code, 404)
        self.assertEqual(self.http.get(path).json()["edges"], [])
        self.assertEqual(len(self.repo.list_pois("北京")), 1)
        key = self.repo.upsert_poi({"city": "北京", "name": "A/B"})["poi_key"]
        self.assertEqual(self.http.delete("/api/knowledge/pois/" + key).status_code, 200)

    def test_blank_input_bad_limit_and_upstream_error(self):
        for key in ("city", "content"):
            response = self.http.post("/api/knowledge/import", json={**GUIDE, key: " "})
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.http.get("/api/knowledge/cities/北京?limit=0").status_code, 422)
        self.llm.invoke.assert_not_called()
        self.llm.invoke.side_effect = RuntimeError("private upstream details")
        response = self.http.post("/api/knowledge/import", json=GUIDE)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("private", response.text)
        self.assertEqual(self.http.get("/api/knowledge/cities").json(), {"items": []})
