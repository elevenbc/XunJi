"""运行时配置 API 路由"""

import asyncio
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ...config import get_runtime_settings, update_runtime_settings
from ...services.amap_service import reset_amap_service
from ...services.llm_service import reset_llm
from ...services import xhs_service
from ...agents.trip_planner_agent import reset_trip_planner_agent

router = APIRouter(prefix="/settings", tags=["运行时配置"])


class RuntimeSettingsPayload(BaseModel):
    """前端设置页提交的运行时配置。"""

    vite_amap_web_key: Optional[str] = Field(default=None, description="高德 Web 服务 Key")
    vite_amap_web_js_key: Optional[str] = Field(default=None, description="高德 JS SDK Key")
    google_maps_api_key: Optional[str] = Field(default=None, description="Google Maps API Key")
    google_maps_proxy: Optional[str] = Field(default=None, description="Google Maps 代理地址")
    xhs_cookie: Optional[str] = Field(default=None, description="小红书 Cookie")
    openai_api_key: Optional[str] = Field(default=None, description="LLM API Key")
    openai_base_url: Optional[str] = Field(default=None, description="LLM Base URL")
    openai_model: Optional[str] = Field(default=None, description="LLM 模型")


@router.get("")
async def get_settings():
    """获取当前运行时配置。"""
    return {
        "success": True,
        "message": "ok",
        "data": get_runtime_settings(),
    }


@router.post("/test-xhs")
async def test_xhs_cookie():
    try:
        if not (xhs_service.get_settings().xhs_cookie or "").strip():
            return {"valid": False, "reason": "unconfigured", "message": "尚未配置小红书 Cookie，请填写并保存设置。"}
        client = xhs_service.get_xhs_client()
        await asyncio.to_thread(client.search_notes, keyword="旅游攻略", page_size=1)
        return {"valid": True, "message": "小红书 Cookie 有效，可正常搜索攻略"}
    except xhs_service.XHSCookieExpiredError as exc:
        return {"valid": False, "reason": "expired", "message": str(exc) or "小红书登录已过期，请更新 Cookie。"}
    except xhs_service.XHSFetchError as exc:
        return {"valid": False, "reason": "error", "message": str(exc) or "小红书搜索失败，请稍后重试。"}
    except Exception:
        return {"valid": False, "reason": "error", "message": "检测失败，请检查网络和 Cookie 格式后重试。"}


@router.put("")
async def save_settings(payload: RuntimeSettingsPayload):
    """保存运行时配置并立即生效。"""
    try:
        updates = payload.model_dump(exclude_unset=True)
        updated = update_runtime_settings(updates)
        if "xhs_cookie" in updates:
            xhs_service.clear_xhs_photo_cache()

        # 重置单例，确保新配置立即生效
        reset_llm()
        reset_amap_service()
        reset_trip_planner_agent()

        return {
            "success": True,
            "message": "配置已保存并立即生效",
            "data": updated,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"保存配置失败: {str(e)}") from e
