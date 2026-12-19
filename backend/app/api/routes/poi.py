"""POI相关API路由"""

from loguru import logger
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from typing import Annotated, Optional
from ...services.amap_service import get_amap_service

router = APIRouter(prefix="/poi", tags=["POI"])


class POIDetailResponse(BaseModel):
    """POI详情响应"""
    success: bool
    message: str
    data: Optional[dict] = None


@router.get(
    "/detail/{poi_id}",
    response_model=POIDetailResponse,
    summary="获取POI详情",
    description="根据POI ID获取详细信息,包括图片"
)
async def get_poi_detail(poi_id: str):
    """
    获取POI详情
    
    Args:
        poi_id: POI ID
        
    Returns:
        POI详情响应
    """
    try:
        amap_service = get_amap_service()
        
        # 调用高德地图POI详情API
        result = await amap_service.aget_poi_detail(poi_id)
        
        return POIDetailResponse(
            success=True,
            message="获取POI详情成功",
            data=result
        )
        
    except Exception as e:
        logger.error("获取 POI 详情失败: {}", e)
        raise HTTPException(
            status_code=500,
            detail=f"获取POI详情失败: {str(e)}"
        )


@router.get(
    "/search",
    summary="搜索POI",
    description="根据关键词搜索POI"
)
async def search_poi(keywords: str, city: str = "", citylimit: bool = False,
                     limit: Annotated[int, Query(ge=1, le=20)] = 8):
    """
    搜索POI

    Args:
        keywords: 搜索关键词
        city: 城市名称

    Returns:
        搜索结果
    """
    try:
        amap_service = get_amap_service()
        result = await amap_service.asearch_poi(keywords, city=city, citylimit=citylimit, limit=limit)

        return {
            "success": True,
            "message": "搜索成功",
            "data": result
        }

    except Exception as e:
        logger.error("搜索 POI 失败: {}", type(e).__name__)
        raise HTTPException(
            status_code=500,
            detail="搜索POI失败"
        )


@router.get(
    "/photo",
    summary="获取景点图片",
    description="根据景点名称从小红书获取图片"
)
async def get_attraction_photo(name: str, city: Optional[str] = None):
    """
    获取景点图片

    Args:
        name: 景点名称
        city: 所在城市

    Returns:
        图片URL
    """
    photo_url = ""
    try:
        from ...config import get_settings
        from ...services.xhs_service import get_photo_from_xhs

        if get_settings().xhs_cookie.strip():
            keyword = f"{city or ''} {name} 风景".strip()
            photo_url = await get_photo_from_xhs(keyword) or ""
    except Exception as exc:
        logger.debug("景点图片不可用: {}", type(exc).__name__)

    return {"success": True, "data": {"name": name, "photo_url": photo_url}}
