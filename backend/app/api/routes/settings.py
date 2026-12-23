"""运行时配置 API 路由"""

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ...config import get_runtime_settings, update_runtime_settings
from ...services.amap_service import reset_amap_service
from ...services.llm_service import reset_llm
from ...services import xhs_service
from ...services.xhs_login_service import save_xhs_cookie, validate_xhs_cookie, xhs_login_manager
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


class XhsCookieImportPayload(BaseModel):
    raw: str


async def _check_saved_xhs_cookie():
    valid, *reason, message = await validate_xhs_cookie()
    return {"valid": valid, "reason": reason[0] if reason else None, "message": message}


@router.post("/test-xhs")
async def test_xhs_cookie():
    return await _check_saved_xhs_cookie()


@router.post("/xhs/import-cookie")
async def import_xhs_cookie(payload: XhsCookieImportPayload):
    normalized = xhs_service.normalize_xhs_cookie(payload.raw)
    if not xhs_service.has_required_xhs_cookie_fields(normalized):
        raise HTTPException(
            status_code=422,
            detail="未能识别出有效的小红书 Cookie（需包含 a1 和 web_session），请复制完整的 Cookie、请求头或 cURL 命令。",
        )
    updated = save_xhs_cookie(normalized)
    return {"success": True, "data": updated, **await _check_saved_xhs_cookie()}


@router.post("/xhs/login/start")
async def start_xhs_login(switch_account: bool = False):
    try:
        return await xhs_login_manager.start(switch_account=switch_account)
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc)) from exc


@router.get("/xhs/login/status")
async def get_xhs_login_status():
    return xhs_login_manager.status()


@router.post("/xhs/login/retry")
async def retry_xhs_login(session_id: str):
    try:
        return xhs_login_manager.retry(session_id)
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc)) from exc


@router.post("/xhs/login/cancel")
async def cancel_xhs_login():
    return await xhs_login_manager.cancel()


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
