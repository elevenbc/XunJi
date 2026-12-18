"""Shared coordinate checks and great-circle distances for domestic POIs."""

import math


def is_domestic(longitude: float | None, latitude: float | None) -> bool:
    return (isinstance(longitude, (float, int)) and isinstance(latitude, (float, int))
            and 73 <= longitude <= 136 and 18 <= latitude <= 54)


def haversine_meters(a: tuple[float, float], b: tuple[float, float]) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371000 * 2 * math.asin(min(1, math.sqrt(h)))
