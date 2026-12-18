"""Import and manage city travel knowledge."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from ...knowledge_graph.city_graph import CityKnowledgeGraph
from ...services.knowledge_ingestion import ExtractionError, import_user_guide
from ...storage.knowledge_repository import KnowledgeRepository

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


@router.post("/import")
async def import_guide(guide: GuideImport, repository: Repository):
    try:
        result = await asyncio.to_thread(import_user_guide, **guide.model_dump(), repository=repository)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except ExtractionError as exc:
        raise HTTPException(502, detail=str(exc)) from exc
    return {"success": True, **{k: result[k] for k in ("city", "notes_saved", "pois_saved", "edges_saved", "pois")}}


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
