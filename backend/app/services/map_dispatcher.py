"""国内景点地理编码，保留旧调用方使用的参数。"""

from typing import Literal

from .amap_service import get_amap_service


def reset_google_geo_failure() -> None:
    """兼容旧调用方，国内地图无需重置失败状态。"""


def get_map_provider() -> Literal["amap"]:
    return "amap"


def geocode_unified(
    address: str,
    city: str | None = None,
    address_en: str | None = None,
    *,
    address_zh: str | None = None,
) -> dict | None:
    """小红书采集时优先使用中文地名。"""
    location = get_amap_service().geocode(address_zh or address, city)
    return location.model_dump() if location is not None else None
