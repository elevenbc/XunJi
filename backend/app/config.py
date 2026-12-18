"""配置管理模块"""

import os
import json
from pathlib import Path
from typing import List, Dict, Any
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings
from dotenv import load_dotenv
from loguru import logger

from .storage.database import get_default_db_path

# 加载环境变量
# 首先尝试加载当前目录的.env
load_dotenv()


class Settings(BaseSettings):
    """应用配置"""

    # 应用基本配置
    app_name: str = "TripStar 国内 AI 旅行规划工作台"
    app_version: str = "2.0.0"
    debug: bool = False

    # 服务器配置
    host: str = "0.0.0.0"
    port: int = 8000

    # CORS配置 - 使用字符串,在代码中分割
    cors_origins: str = "http://localhost:5173,http://localhost:3000,http://127.0.0.1:5173,http://127.0.0.1:3000"

    # 高德地图API配置
    vite_amap_web_key: str = ""
    vite_amap_web_js_key: str = ""

    # 仅为兼容旧版设置页保留
    google_maps_api_key: str = ""
    google_maps_proxy: str = ""

    # 小红书配置
    xhs_cookie: str = ""

    # LLM配置 (支持 OpenAI / Anthropic 兼容接口)
    llm_provider: str = Field(
        default="openai",
        validation_alias=AliasChoices("LLM_PROVIDER", "PROVIDER"),
    )
    openai_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("OPENAI_API_KEY", "LLM_API_KEY"),
    )
    openai_base_url: str = Field(
        default="https://api.openai.com/v1",
        validation_alias=AliasChoices("OPENAI_BASE_URL", "LLM_BASE_URL"),
    )
    openai_model: str = Field(
        default="gpt-4",
        validation_alias=AliasChoices("OPENAI_MODEL", "LLM_MODEL_ID"),
    )
    anthropic_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"),
    )
    anthropic_base_url: str = Field(
        default="https://api.anthropic.com",
        validation_alias=AliasChoices("ANTHROPIC_BASE_URL", "CLAUDE_BASE_URL"),
    )
    anthropic_model: str = Field(
        default="claude-sonnet-4-20250514",
        validation_alias=AliasChoices("ANTHROPIC_MODEL", "CLAUDE_MODEL"),
    )

    # 日志配置
    log_level: str = "INFO"

    class Config:
        env_file = ".env"
        case_sensitive = False
        extra = "ignore"  # 忽略额外的环境变量

    def get_cors_origins_list(self) -> List[str]:
        """获取CORS origins列表"""
        return [origin.strip() for origin in self.cors_origins.split(',')]


# 创建全局配置实例
settings = Settings()
_RUNTIME_SETTINGS_FILE = Path(__file__).resolve().parent.parent / "runtime_settings.json"
_RUNTIME_SETTING_KEYS = {
    "vite_amap_web_key",
    "vite_amap_web_js_key",
    "google_maps_api_key",
    "google_maps_proxy",
    "xhs_cookie",
    "llm_provider",
    "openai_api_key",
    "openai_base_url",
    "openai_model",
    "anthropic_api_key",
    "anthropic_base_url",
    "anthropic_model",
}


def _load_runtime_overrides() -> Dict[str, Any]:
    """加载本地持久化的运行时配置覆盖项。"""
    if not _RUNTIME_SETTINGS_FILE.exists():
        return {}
    try:
        with open(_RUNTIME_SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {k: data[k] for k in _RUNTIME_SETTING_KEYS if k in data}
    except Exception as e:
        logger.warning("读取运行时配置失败，已回退到环境变量: {}", e)
    return {}


def _persist_runtime_overrides(overrides: Dict[str, Any]) -> None:
    """持久化运行时配置覆盖项。"""
    _RUNTIME_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(_RUNTIME_SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(overrides, f, ensure_ascii=False, indent=2)


def _sync_env_from_settings() -> None:
    """将运行时配置同步到环境变量，兼容读取 env 的第三方组件。"""
    if settings.llm_provider:
        os.environ["LLM_PROVIDER"] = settings.llm_provider
    if settings.openai_api_key:
        os.environ["OPENAI_API_KEY"] = settings.openai_api_key
        os.environ["LLM_API_KEY"] = settings.openai_api_key
    if settings.openai_base_url:
        os.environ["OPENAI_BASE_URL"] = settings.openai_base_url
        os.environ["LLM_BASE_URL"] = settings.openai_base_url
    if settings.openai_model:
        os.environ["OPENAI_MODEL"] = settings.openai_model
        os.environ["LLM_MODEL_ID"] = settings.openai_model
    if settings.anthropic_api_key:
        os.environ["ANTHROPIC_API_KEY"] = settings.anthropic_api_key
        os.environ["CLAUDE_API_KEY"] = settings.anthropic_api_key
    if settings.anthropic_base_url:
        os.environ["ANTHROPIC_BASE_URL"] = settings.anthropic_base_url
        os.environ["CLAUDE_BASE_URL"] = settings.anthropic_base_url
    if settings.anthropic_model:
        os.environ["ANTHROPIC_MODEL"] = settings.anthropic_model
        os.environ["CLAUDE_MODEL"] = settings.anthropic_model


def _apply_runtime_overrides(overrides: Dict[str, Any]) -> None:
    """将覆盖项应用到全局 settings 实例。"""
    for key, value in overrides.items():
        if key in _RUNTIME_SETTING_KEYS and hasattr(settings, key):
            setattr(settings, key, value if value is not None else "")
    _sync_env_from_settings()


_runtime_overrides = _load_runtime_overrides()
_apply_runtime_overrides(_runtime_overrides)

_SECRET_SETTING_KEYS = {
    "openai_api_key",
    "xhs_cookie",
    "vite_amap_web_key",
}
_MASK_CHAR = "\u2022"


def _mask_secret(value: str) -> str:
    """返回不可还原掩码，仅保留少量首尾字符供用户辨认。"""
    if not value:
        return ""
    if len(value) <= 8:
        return _MASK_CHAR * 8
    return f"{value[:4]}{_MASK_CHAR * 8}{value[-4:]}"


def get_settings() -> Settings:
    """获取配置实例"""
    return settings


def get_runtime_settings() -> Dict[str, str]:
    """获取当前运行时配置（供前端设置页读取）。

    机密字段以掩码返回；进程内部需要真实值时直接读取 settings。
    """
    raw = {
        "vite_amap_web_key": settings.vite_amap_web_key or "",
        "vite_amap_web_js_key": settings.vite_amap_web_js_key or "",
        "google_maps_api_key": settings.google_maps_api_key or "",
        "google_maps_proxy": settings.google_maps_proxy or "",
        "xhs_cookie": settings.xhs_cookie or "",
        "llm_provider": settings.llm_provider or "",
        "openai_api_key": settings.openai_api_key or "",
        "openai_base_url": settings.openai_base_url or "",
        "openai_model": settings.openai_model or "",
        "anthropic_api_key": settings.anthropic_api_key or "",
        "anthropic_base_url": settings.anthropic_base_url or "",
        "anthropic_model": settings.anthropic_model or "",
    }
    return {
        key: _mask_secret(value) if key in _SECRET_SETTING_KEYS else value
        for key, value in raw.items()
    }


def update_runtime_settings(updates: Dict[str, Any]) -> Dict[str, str]:
    """更新并持久化运行时配置。"""
    global _runtime_overrides

    normalized: Dict[str, str] = {}
    for key, value in updates.items():
        if key not in _RUNTIME_SETTING_KEYS:
            continue
        text = str(value).strip() if value is not None else ""
        # 前端保存未修改的密码框时可能原样回传掩码；这时保持后端真实值不变。
        if _MASK_CHAR in text:
            continue
        normalized[key] = text

    _runtime_overrides.update(normalized)
    _persist_runtime_overrides(_runtime_overrides)
    _apply_runtime_overrides(_runtime_overrides)
    return get_runtime_settings()


def _llm_api_key() -> str:
    if settings.llm_provider.lower() == "anthropic":
        return settings.anthropic_api_key or os.getenv("ANTHROPIC_API_KEY") or os.getenv("CLAUDE_API_KEY", "")
    return settings.openai_api_key or os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY", "")


def validate_config():
    """验证配置是否完整"""
    warnings = []

    if not settings.vite_amap_web_key:
        warnings.append("VITE_AMAP_WEB_KEY未配置，景点地理编码等功能将不可用")

    if not _llm_api_key():
        warnings.append("LLM API Key未配置，AI 生成功能将不可用")

    for warning in warnings:
        logger.warning("配置警告: {}", warning)

    return True


def print_config():
    """记录启动配置，避免输出密钥和 Cookie。"""
    def status(value):
        return "已配置" if value else "未配置"

    logger.info("{} v{} ({}:{})", settings.app_name, settings.app_version, settings.host, settings.port)
    logger.info("高德 Web Key {}，JS Key {}，小红书 Cookie {}",
                status(settings.vite_amap_web_key), status(settings.vite_amap_web_js_key),
                status(settings.xhs_cookie))
    anthropic = settings.llm_provider.lower() == "anthropic"
    logger.info("LLM 提供商 {}，模型 {}，API Key {}", settings.llm_provider,
                settings.anthropic_model if anthropic else settings.openai_model,
                status(_llm_api_key()))
    logger.info("数据库 {}，日志级别 {}", get_default_db_path(), settings.log_level)
