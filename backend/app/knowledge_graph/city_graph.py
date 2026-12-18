"""Build a transient, city-scoped tourism graph from persisted evidence."""

from collections import Counter, defaultdict
from hashlib import sha256

import networkx as nx

from ..services.geo import haversine_meters, is_domestic
from ..storage.knowledge_repository import KnowledgeRepository, normalize_city


ROUTE_RELATIONS = {"PAIRED_WITH", "NEAR_BY"}
STYLES = {
    "city": ("城市", "#4A90D9", 62),
    "zone": ("片区", "#F6BD16", 42),
    "poi": ("景点", "#5AD8A6", 32),
    "tag": ("标签", "#B37FEB", 19),
    "source": ("来源证据", "#13C2C2", 22),
}


def source_id(url: str, title: str, fetched_at: str = "") -> str:
    # URL-less imports often share the default title 用户导入攻略.
    identity = url or f"{title}\0{fetched_at}"
    return "note:" + sha256(identity.encode()).hexdigest()[:20]


def edge_label(edge: dict) -> str:
    relation = edge["relation"]
    if relation == "PAIRED_WITH":
        return f"顺路推荐×{edge['weight']:g}"
    if relation == "NEAR_BY":
        distance = edge.get("distance_km")
        return f"临近 {distance:g}km" if distance is not None else "临近"
    return {"LOCATED_IN": "位于", "HAS_TAG": "标签", "EVIDENCED_BY": "来源"}[relation]


class CityKnowledgeGraph:
    def __init__(self, city: str, repository: KnowledgeRepository | None = None):
        self.city = normalize_city(city)
        # A pair may be both a documented itinerary and geographically close.
        # One edge key per relation keeps the two signals independent.
        self.graph = nx.MultiGraph()
        root = f"city:{self.city}"
        self.graph.add_node(root, node_type="city", name=self.city)
        repo = repository if repository is not None else KnowledgeRepository()
        notes = {}
        titles = defaultdict(list)
        for note in repo.list_notes(self.city, limit=-1):
            nid = f"note:{note['note_id']}"
            self.graph.add_node(nid, node_type="source", name=note["title"] or note["url"] or note["note_id"],
                                url=note["url"], kind=note["source_kind"])
            notes.setdefault(source_id(note["url"], note["title"], note["fetched_at"]), nid)
            if not note["url"]:
                titles[note["title"]].append(nid)

        self.pois = {p["poi_key"]: p for p in repo.list_pois(self.city, limit=-1)}
        for key, poi in self.pois.items():
            self.graph.add_node(key, node_type="poi", **poi)
            parent = root
            if poi["zone"]:
                parent = f"zone:{self.city}:{poi['zone']}"
                self.graph.add_node(parent, node_type="zone", name=poi["zone"])
                self._link(parent, root, "LOCATED_IN")
            self._link(key, parent, "LOCATED_IN")
            for tag in poi["tags"]:
                tid = f"tag:{tag}"
                self.graph.add_node(tid, node_type="tag", name=tag)
                self._link(key, tid, "HAS_TAG")
            for ref in poi["sources"]:
                url, title = ref.get("url", ""), ref.get("title", "")
                identity = source_id(url, title, ref.get("fetched_at", ""))
                nid = notes.get(identity, identity)
                if ref.get("note_id"):
                    nid = f"note:{ref['note_id']}"
                elif not url and len(titles[title]) == 1:
                    nid = titles[title][0]
                if nid not in self.graph:
                    self.graph.add_node(nid, node_type="source", name=title or url or nid,
                                        url=url, kind=ref.get("kind", "note"))
                self._link(key, nid, "EVIDENCED_BY")

        for edge in repo.list_edges(self.city):
            a, b, relation = edge["source_poi_key"], edge["target_poi_key"], edge["relation"]
            if a == b or a not in self.pois or b not in self.pois or relation not in ROUTE_RELATIONS:
                continue
            self._link(a, b, relation, weight=edge["weight"], evidence_note_id=edge["evidence_note_id"],
                       distance_km=edge["metadata"].get("distance_km"))
        self._add_nearby()

    def _link(self, a: str, b: str, relation: str, **data):
        self.graph.add_edge(a, b, key=relation, relation=relation, **data)

    def _add_nearby(self):
        # At latitudes <= 54°, a 3 km step spans < 0.05° longitude and
        # < 0.03° latitude. Only compare against previously visited adjacent cells.
        cells = defaultdict(list)
        for key, poi in self.pois.items():
            lon, lat = poi["longitude"], poi["latitude"]
            if not is_domestic(lon, lat):
                continue
            x, y = int(lon / 0.05), int(lat / 0.03)
            for i in range(x - 1, x + 2):
                for j in range(y - 1, y + 2):
                    for other, point in cells.get((i, j), ()):
                        km = haversine_meters(point, (lon, lat)) / 1000
                        if km > 3 + 1e-12:  # tolerate floating-point noise at exactly 3 km
                            continue
                        distance = round(km, 2)
                        explicit = self.graph.get_edge_data(key, other, "NEAR_BY")
                        if explicit is not None:
                            if explicit["distance_km"] is None:
                                explicit["distance_km"] = distance
                        else:
                            self._link(key, other, "NEAR_BY", distance_km=distance,
                                       weight=round(max(0.5, 3 - distance), 2))
            cells[x, y].append((key, (lon, lat)))

    def route_degree(self, key: str) -> float:
        return sum(data["weight"] for _, _, data in self.graph.edges(key, data=True)
                   if data["relation"] in ROUTE_RELATIONS)

    def stats(self) -> dict:
        types = Counter(nx.get_node_attributes(self.graph, "node_type").values())
        relations = Counter(data["relation"] for _, _, data in self.graph.edges(data=True))
        scores = {key: self.route_degree(key) + poi["mention_count"] for key, poi in self.pois.items()}
        hubs = sorted(scores, key=lambda key: (-scores[key], key))[:5]
        return {
            "city": self.city, "node_count": len(self.graph), "edge_count": self.graph.number_of_edges(),
            "poi_count": len(self.pois), "zone_count": types["zone"],
            "paired_edge_count": relations["PAIRED_WITH"], "nearby_edge_count": relations["NEAR_BY"],
            "top_hubs": [{"poi_key": key, "name": self.pois[key]["name"], "score": round(scores[key], 2)}
                         for key in hubs],
        }

    def to_echarts(self) -> dict:
        categories = [{"name": name, "itemStyle": {"color": color}} for name, color, _ in STYLES.values()]
        nodes = []
        for key, data in self.graph.nodes(data=True):
            kind = data["node_type"]
            _, color, size = STYLES[kind]
            node = dict(data)
            if kind == "poi":
                node["poi_category"] = node.pop("category")
            nodes.append({**node, "id": key, "category": list(STYLES).index(kind),
                          "symbolSize": size, "itemStyle": {"color": color}})
        edges = [{"source": a, "target": b, **data, "label": edge_label(data)}
                 for a, b, data in self.graph.edges(data=True)]
        return {"city": self.city, "nodes": nodes, "edges": edges, "categories": categories, "stats": self.stats()}
