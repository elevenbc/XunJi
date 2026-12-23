"""Shared coordinate checks and great-circle distances for domestic POIs."""

import math
import re


_MODIFIERS = re.compile(
    r"(?:适合|适宜|周末|平日|工作日|节假日|清晨|早上|上午|中午|下午|傍晚|黄昏|晚上|夜间|"
    r"带(?:长辈|老人|父母|孩子|娃)|亲子|轻松|休闲|慢游|慢行|节奏|别太赶|不要太赶|放慢|一点|出游|游玩)+"
)
_EXPERIENCE = re.compile(
    r"(?:地道|当地|本地)?(?:火锅|小吃|美食|夜景|自然风景|大熊猫)|"
    r"(?:老?茶馆)?喝茶(?:慢游)?|.*或.*(?:风景|慢游|喝茶)|"
    r".*市区(?:取车点|还车点)|.*(?:附近|靠近).*(?:民宿|酒店)(?:[（(].*?[）)])?"
)


def is_geocodable(value: str) -> bool:
    """Keep preference fragments in the brief, but don't geocode them as addresses."""
    text = re.sub(r"\s+", "", value or "")
    return bool(text and not _MODIFIERS.fullmatch(text) and not _EXPERIENCE.fullmatch(text))


def is_domestic(longitude: float | None, latitude: float | None) -> bool:
    return (isinstance(longitude, (float, int)) and isinstance(latitude, (float, int))
            and 72 <= longitude <= 136 and 3 <= latitude <= 54)


def haversine_meters(a: tuple[float, float], b: tuple[float, float]) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371000 * 2 * math.asin(min(1, math.sqrt(h)))
