"""Destination-scoped lexical + dense ranking. Route edges never enter the relevance score."""
from collections import Counter, defaultdict
import logging
import math
import re
import unicodedata

from ..planner.candidates import normalize_poi_name
from . import vectors

log = logging.getLogger(__name__)
ALIASES = {
    ("北京", "故宫博物院"): ("故宫", "紫禁城"),
    ("北京", "国家体育场"): ("鸟巢",),
    ("北京", "国家游泳中心"): ("水立方",),
    ("上海", "上海迪士尼乐园"): ("迪士尼", "上海迪士尼"),
    ("西安", "秦始皇帝陵博物院"): ("兵马俑", "秦始皇兵马俑"),
    ("成都", "成都大熊猫繁育研究基地"): ("熊猫基地", "成都熊猫基地"),
    ("重庆", "洪崖洞民俗风貌区"): ("洪崖洞",),
}
INDOOR = ("室内", "博物馆", "博物院", "美术馆", "纪念馆", "展馆", "科技馆", "书店", "商场", "演艺")


# Exact terms must never resolve to a child attraction just because it mentions the parent.
def names(p):
    name = normalize_poi_name(p["name"])
    short = name.removeprefix(p["city"])
    aliases = {normalize_poi_name(a) for a in ALIASES.get((p["city"], p["name"]), ())}
    aliases.add(name)
    if len(short) >= 2:
        aliases.add(short)
    return aliases


def excluded(p, terms):
    aliases = names(p)
    return any(t and any(t in a for a in aliases) for t in terms)


def document(p):
    """Do not treat generated prose, location links or source counts as experience evidence."""
    fields = [p["name"], *sorted(names(p) - {normalize_poi_name(p["name"])}), p["zone"], p["category"]]
    if any(s.get("kind") != "amap" for s in p["sources"]):
        summary = p["summary"].removeprefix("笔记看点 · ").strip()
        if "主题安排游览" in summary:
            summary = ""
        summary = re.split(r"(?:距离?|离).{0,45}?(?:直线约|约?\s*\d+(?:\.\d+)?\s*(?:公里|千米|米|km))", summary, 1)[0]
        fields.extend([*p["tags"], summary])
    return " ".join(dict.fromkeys(s.strip() for s in fields if s.strip())).casefold()


def tokens(text):
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", unicodedata.normalize("NFKC", text).casefold()):
        if word.isascii() or len(word) == 1:
            yield word
        else:
            yield from (word[i:i+2] for i in range(len(word)-1))


class BM25:
    """Chinese bigrams and Latin words, with city-local document frequencies."""
    def __init__(self, docs):
        self.postings = defaultdict(list)
        lengths = {}
        for key, text in docs.items():
            freq = Counter(tokens(text))
            lengths[key] = sum(freq.values())
            for word, tf in freq.items():
                self.postings[word].append((key, tf))
        self.n = len(docs)
        avg = sum(lengths.values()) / max(self.n, 1) or 1
        self.norm = {k: 1.2 * (.25 + .75 * n / avg) for k, n in lengths.items()}

    def scores(self, query):
        scores = Counter()
        for word in sorted(set(tokens(query))):
            posting = self.postings.get(word, ())
            idf = math.log1p((self.n - len(posting) + .5) / (len(posting) + .5))
            for key, tf in posting:
                scores[key] += idf * 2.2 * tf / (tf + self.norm[key])
        return scores


def rrf(*channels, offset=60):
    fused = Counter()
    for scores in channels:
        # Equal BM25 scores get equal reciprocal ranks, independent of insertion order.
        previous = None
        for pos, k in enumerate(sorted(scores, key=lambda k: (-scores[k], k)), 1):
            if scores[k] != previous:
                rank = pos
                previous = scores[k]
            fused[k] += 1 / (offset + rank)
    return fused


class Ranker:
    def __init__(self, pois):
        self.pois = pois
        self.docs = {k: document(p) for k, p in pois.items()}
        self.bm25 = BM25(self.docs)
        self.lookup = defaultdict(set)
        for k, p in pois.items():
            for a in names(p):
                self.lookup[a].add(k)

    def resolve(self, query):
        matches = self.lookup.get(normalize_poi_name(query), ())
        literal = [k for k in matches if self.pois[k]["name"] == query]
        if len(literal) == 1:
            return literal[0]
        return next(iter(matches)) if len(matches) == 1 else None

    def rank(self, text, preferences=(), adverse=False, *, dense=None, lexical=True, tie_zero=True):
        exact = self.resolve(text)
        query = " ".join([text, *preferences]).strip()
        sparse = self.bm25.scores(query) if lexical else {}
        # Both channels search the whole destination. A zero BM25 score is
        # a tie after the last positive match, not an absent candidate.
        if tie_zero and sparse and dense:
            sparse = {k: sparse[k] for k in self.docs}
        scores = rrf(sparse, dense or {})

        def order(k):
            doc = self.docs[k]
            indoor = adverse and any(t in doc for t in INDOOR)
            preferences_hit = sum(bool(p) and p in doc for p in preferences)
            return (k != exact, -int(indoor), -preferences_hit, -scores[k],
                    -self.pois[k]["mention_count"], k)
        return sorted(self.docs, key=order)

    def retrieve(self, db_path, city, text, preferences, adverse, stats):
        query = " ".join([text, *preferences]).strip()
        model = vectors.configured_model(db_path)
        dense = None
        stats["retrieval"] = "bm25"
        if model and query and self.docs:
            try:
                dense = vectors.similarities(db_path, city, self.docs, query, model)
                stats["retrieval"] = f"bm25+{model}"
            except Exception as exc:
                stats["embedding_error"] = type(exc).__name__
                log.warning("Local embedding unavailable (%s), using BM25", type(exc).__name__)
        return self.rank(text, preferences, adverse, dense=dense)
