import os
import unittest
from unittest.mock import patch

from app.knowledge_graph.hybrid import Ranker, document, rrf
from app.knowledge_graph.retriever import retrieve_city_subgraph
from app.knowledge_graph import vectors
from app.storage.knowledge_repository import KnowledgeRepository
from test_domestic_planning import temporary_storage

SOURCE = {"kind": "xhs", "title": "游记", "url": "", "fetched_at": "2026-01-01"}


class HybridTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(temporary_storage())
        self.db = KnowledgeRepository(root/"test.db")
        self.enterContext(patch.dict(os.environ, TRIPSTAR_EMBEDDING="off"))

    def add(self, name, **kw):
        return self.db.upsert_poi({"city": "北京", "name": name, "sources": [SOURCE], **kw})

    def retrieve(self, **kw):
        return retrieve_city_subgraph("北京", repository=self.db, **kw)

    def test_name_overrides_child_and_fuzzy_match(self):
        self.add("故宫博物院")
        self.add("故宫博物院-御花园", summary="故宫博物院", tags=["故宫"])
        ctx = self.retrieve(free_text="紫禁城", top_k_pois=1)
        self.assertEqual(ctx.selected_pois[0]["name"], "故宫博物院")
        self.assertIn("待核验", ctx.prompt_text)
        ctx = self.retrieve(required=["紫禁城"], goals=["故宫博物院"], free_text="赏花")
        self.assertEqual([p["name"] for p in ctx.required_pois], ["故宫博物院"])
        self.assertEqual(len(ctx.all_pois), 2)
        self.assertFalse(self.retrieve(required=["故宫博物院"], exclusions=["紫禁城"]).required_pois)

    def test_no_alias_guessing(self):
        a = self.add("云峰景区")
        b = self.add("云峰风景区")
        ranker = Ranker({"a":a, "b":b})
        self.assertIsNone(ranker.resolve("云峰"))
        self.assertEqual(ranker.resolve("云峰景区"), "a")

    def test_document_only_contains_own_evidence(self):
        p = self.add("古街", summary="手工体验。距武侯祠直线约0.3公里", tags=["亲子"])
        self.assertIn("手工体验", document(p))
        self.assertNotIn("武侯祠", document(p))
        self.assertNotIn("主题", document(dict(p, summary="可按街区主题安排游览。距武侯祠直线约1公里")))
        self.assertNotIn("亲子", document(dict(p, sources=[{"kind":"amap"}])))
        self.assertNotIn("手工体验", document(dict(p, sources=[])))

    def test_rrf_ties_and_zero_score(self):
        self.assertEqual(rrf({"b":1, "a":1})["a"], rrf({"b":1, "a":1})["b"])
        r = Ranker({"a":self.add("长城", tags=["历史"]), "b":self.add("铁道博物馆"),
                    "c":self.add("草地")})
        self.assertEqual(r.rank("铁路历史", dense={"a":.1, "b":.9, "c":.4})[0], "b")

    def test_optional_dense_runtime_and_failure(self):
        self.add("城市博物馆")
        self.add("野生动物园")
        with patch.dict(os.environ, TRIPSTAR_EMBEDDING="qwen"), patch.object(vectors, "similarities") as encode:
            encode.side_effect = lambda path, city, docs, q, model: {k: int("动物" in k) for k in docs}
            self.assertEqual(self.retrieve(free_text="小朋友看大象").selected_pois[0]["name"], "野生动物园")
            encode.side_effect = RuntimeError("Unavailable")
            ctx = self.retrieve(free_text="博物馆")
            self.assertEqual(ctx.stats["retrieval"], "bm25")
            self.assertEqual(ctx.stats["embedding_error"], "RuntimeError")
            self.assertEqual(ctx.selected_pois[0]["name"], "城市博物馆")

    def test_far_or_unsourced_neighbors_are_never_detours(self):
        a = self.add("古城", longitude=116, latitude=40)
        b = self.add("远山", longitude=118, latitude=40)
        self.add("近湖", longitude=116.001, latitude=40, sources=[])
        self.add("近塔", longitude=116.002, latitude=40)
        self.db.upsert_edge("北京", a["poi_key"], b["poi_key"], "PAIRED_WITH", weight_delta=50)
        ctx = self.retrieve(free_text="古城", top_k_pois=1, exclusions=["近塔"])
        self.assertEqual(ctx.nearby_pois, [])
        self.assertNotIn("近塔", ctx.prompt_text)

    def test_incremental_index_and_version(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("optional embedding dependencies")
        with patch.object(vectors, "encoder") as loader:
            fake = loader.return_value
            fake.dim = 2
            fake.version = "one"
            fake.encode.side_effect = lambda texts: np.array([[1.,0.] for _ in texts], dtype="<f4")
            def refresh(docs):
                return vectors.documents(self.db.db_path, "北京", docs, "qwen", prune=True)[1]
            docs = {"a":"A", "b":"B"}
            self.assertEqual(refresh(docs), 2)
            self.assertEqual(refresh(docs), 0)
            self.assertEqual(refresh({"b":"B2"}), 1)
            self.assertEqual(refresh({"a":"A", "b":"B2"}), 1)
            fake.version = "two"
            self.assertEqual(refresh(docs), 2)
