"""景点采集默认使用高德，保留显式选择其他地图供应商的兼容入口。"""

import threading
from typing import Optional, Literal

from loguru import logger

from ..config import get_settings


MapProvider = Literal["google", "amap"]

# 全局标志位：记录 Google 地理编码是否失败过，避免对每个景点都重复尝试并超时
_google_geo_failed_flag = False
_google_geo_lock = threading.Lock()


def reset_google_geo_failure() -> None:
    """清除 Google 地理编码失败标记。

    一次网络抖动会让当前进程后续全部短路到高德；配置更新后应允许重新尝试。
    """
    global _google_geo_failed_flag
    with _google_geo_lock:
        _google_geo_failed_flag = False

def get_map_provider() -> MapProvider:
    """根据当前运行时配置判断应使用哪个地图供应商。

    优先级: Google Maps API Key 已配置 → google,
            否则 → amap (高德 REST)
    """
    settings = get_settings()
    if settings.google_maps_api_key:
        return "google"
    return "amap"


def geocode_unified(
    address: str, city: str, *, address_zh: str = "", address_en: str = "", provider: MapProvider = "amap"
) -> Optional[dict]:
    """小红书景点使用中文名称匹配国内 POI，不受旧版 Google 配置影响。"""
    global _google_geo_failed_flag
    if provider == "google":
        should_try_google = False
        with _google_geo_lock:
            if not _google_geo_failed_flag:
                should_try_google = True

        if should_try_google:
            from .google_map_service import get_google_map_service  # noqa: delay import
            svc = get_google_map_service()
            if svc:
                # Google 对英文地名更友好，优先使用英文地址
                google_address = address_en or address
                loc = svc.geocode(google_address, city)
                if loc:
                    return {"longitude": loc.longitude, "latitude": loc.latitude}

            # 第一次解析失败，标记为全局不可用；并发场景下只允许一个线程打印。
            with _google_geo_lock:
                if not _google_geo_failed_flag:
                    _google_geo_failed_flag = True
                    logger.warning("Google 地理编码失败，后续景点采用高德")

    from .amap_service import get_amap_service

    pois = get_amap_service().search_poi(address_zh or address, city, limit=1)
    return pois[0].location.model_dump() if pois else None
