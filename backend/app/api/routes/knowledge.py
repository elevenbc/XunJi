"""Import and manage city travel knowledge."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from ...knowledge_graph.city_graph import CityKnowledgeGraph
from ...knowledge_graph.retriever import retrieve_city_subgraph
from ...services.knowledge_ingestion import ExtractionError, import_user_guide, ingest_notes_into_kb
from ...services.xhs_service import XHSCookieExpiredError, XHSFetchError, preview_xhs_notes
from ...storage.database import get_default_db_path
from ...storage.knowledge_repository import KnowledgeRepository, normalize_city

router = APIRouter(prefix="/knowledge", tags=["旅行知识库"])


def get_repository() -> KnowledgeRepository:
    return KnowledgeRepository()


Repository = Annotated[KnowledgeRepository, Depends(get_repository)]


class GuideImport(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    city: str = Field(min_length=1)
    content: str = Field(min_length=1)
    title: str = "用户导入攻略"
    url: str = ""


class XhsQuery(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    city: str = Field(min_length=1)
    keywords: str = "景点"
    limit: int = 8


class XhsNote(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    note_id: str = Field(min_length=1)
    title: str
    url: str
    text: str = Field(min_length=1)
    fetched_at: str = ""


class XhsIngest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    city: str = Field(min_length=1)
    keywords: str = ""
    notes: list[XhsNote] = Field(min_length=1)


def _city(value: str) -> str:
    city = normalize_city(value)
    if not city:
        raise HTTPException(422, detail="请输入城市名称")
    return city


@router.post("/xhs/search")
async def search_xhs(query: XhsQuery):
    city, keywords = _city(query.city), query.keywords or "景点"
    # A first search must not create the database or initialize any tables.
    repository = KnowledgeRepository(read_only=True) if get_default_db_path().is_file() else None
    try:
        items = await asyncio.to_thread(preview_xhs_notes, city, keywords, limit=query.limit, repository=repository)
    except XHSCookieExpiredError as exc:
        detail = str(exc)
        if "设置" not in detail or "Cookie" not in detail:
            detail += " 请在右上角「设置」中更新小红书 Cookie。"
        raise HTTPException(401, detail=detail.strip()) from exc
    except XHSFetchError as exc:
        raise HTTPException(502, detail=str(exc) or "小红书搜索失败，请稍后重试。") from exc
    return {"success": True, "city": city, "keywords": keywords, "items": items}


def _ingest_response(result: dict) -> dict:
    return {"success": True, **{k: result[k] for k in ("city", "notes_saved", "pois_saved", "edges_saved", "pois")}}


@router.post("/xhs/ingest")
async def ingest_xhs(payload: XhsIngest, repository: Repository):
    city = _city(payload.city)
    notes = {note.note_id: note.model_dump() for note in payload.notes}
    try:
        result = await asyncio.to_thread(ingest_notes_into_kb, city, list(notes.values()),
                                         repository=repository, keywords=payload.keywords)
    except ExtractionError as exc:
        raise HTTPException(502, detail=str(exc)) from exc
    await asyncio.to_thread(repository.invalidate_search_cache, city)
    return _ingest_response(result)


@router.post("/import")
async def import_guide(guide: GuideImport, repository: Repository):
    try:
        result = await asyncio.to_thread(import_user_guide, **guide.model_dump(), repository=repository)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except ExtractionError as exc:
        raise HTTPException(502, detail=str(exc)) from exc
    return _ingest_response(result)


class RetrievalQuery(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    city: str = Field(min_length=1, max_length=80)
    query: str = Field(min_length=1, max_length=1000)
    required: list[str] = Field(default_factory=list, max_length=20)
    exclusions: list[str] = Field(default_factory=list, max_length=20)


@router.post("/retrieve")
def preview_retrieval(payload: RetrievalQuery, repository: Repository):
    """Preview the local retriever without running collection, maps or the planner."""
    ctx = retrieve_city_subgraph(_city(payload.city), repository=repository, free_text=payload.query,
                                required=payload.required, exclusions=payload.exclusions)
    return {"city": ctx.city, "mode": ctx.stats.get("retrieval", "empty"),
            "fallback": "embedding_error" in ctx.stats,
            "required": [p["name"] for p in ctx.required_pois],
            "results": [p["name"] for p in ctx.selected_pois],
            "neighbors": [p["name"] for p in ctx.nearby_pois], "routes": ctx.paired_routes}


@router.get("/cities")
def list_cities(repository: Repository):
    return {"items": repository.list_cities_summary()}


@router.get("/cities/{city}/graph")
def city_graph(city: str, repository: Repository):
    return CityKnowledgeGraph(city, repository).to_echarts()


@router.get("/cities/{city}")
def city_detail(city: str, repository: Repository, category: str | None = None, tag: str | None = None,
                limit: int = Query(100, ge=1, le=1000)):
    return {"city": city, "pois": repository.list_pois(city, category=category, tag=tag, limit=limit),
            "edges": repository.list_edges(city), "notes": repository.list_notes(city)}


@router.delete("/pois/{poi_key:path}")
def delete_poi(poi_key: str, repository: Repository):
    if not repository.delete_poi(poi_key):
        raise HTTPException(404, detail="未找到景点")
    return {"success": True, "deleted": poi_key}
