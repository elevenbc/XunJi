"""小红书搜索服务 - 基于 Spider_XHS 原生签名引擎

彻底替换第三方 xhs 库，使用本地 JS 签名 + 直连 edith.xiaohongshu.com API，
解决 300011 账号异常风控误杀问题。
"""

import json
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Optional

import httpx
import requests
from loguru import logger

from ..config import get_settings
from ..storage.knowledge_repository import KnowledgeRepository, merge_sources
from .amap_service import get_amap_service
from .knowledge_ingestion import ExtractionError, ingest_notes_into_kb, poi_evidence
from .xhs_sign.sign_util import generate_request_params, generate_x_b3_traceid

_amap_geocode_warning_lock = threading.Lock()
_amap_geocode_warning_keys: set[tuple[str, str]] = set()


class XHSCookieExpiredError(Exception):
    """小红书 Cookie 过期致命异常，用于向前端报警"""
    pass


class XHSFetchError(Exception):
    """小红书普通抓取异常；区别于 Cookie 过期/风控。"""
    pass


# ============ Cookie 处理 ============

def normalize_xhs_cookie(cookie: str) -> str:
    """兼容 Cookie 请求头字符串和浏览器导出的 JSON Cookie 列表。"""
    normalized = cookie.strip()
    if not normalized:
        return normalized

    if len(normalized) >= 2 and normalized[0] == normalized[-1] and normalized[0] in {"'", '"'}:
        normalized = normalized[1:-1].strip()

    cookie_items = None
    if normalized.startswith("[") and normalized.endswith("]"):
        try:
            cookie_items = json.loads(normalized)
        except json.JSONDecodeError:
            cookie_items = None
    elif normalized.startswith("{") and '"name"' in normalized and '"value"' in normalized:
        try:
            cookie_items = json.loads(f"[{normalized}]")
        except json.JSONDecodeError:
            cookie_items = None

    if isinstance(cookie_items, list):
        pairs = []
        for item in cookie_items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            value = str(item.get("value", "")).strip()
            if name:
                pairs.append(f"{name}={value}")
        if pairs:
            logger.info("已将 JSON 格式的小红书 Cookie 转换为请求头字符串格式。")
            return "; ".join(pairs)

    return normalized


# ============ 原生小红书 API 客户端 ============

class XhsNativeClient:
    """
    使用 Spider_XHS 签名引擎直连小红书 API 的原生客户端。
    不依赖任何第三方 xhs Python 库，通过 PyExecJS 调用本地 JS
    生成 x-s / x-t / x-s-common 等完整签名，彻底绕过 300011 风控。
    """
    BASE_URL = "https://edith.xiaohongshu.com"

    def __init__(self, cookies_str: str):
        self.cookies_str = cookies_str
        self._session = requests.Session()
        self._session.trust_env = False

    def search_notes(self, keyword: str, page: int = 1, sort_type: int = 0,
                     page_size: int = 20) -> dict:
        """
        搜索笔记 - 直连 /api/sns/web/v1/search/notes
        
        Args:
            keyword: 搜索关键词
            page: 页码
            sort_type: 排序方式 0综合 1最新 2最多点赞
            page_size: 每页数量
            
        Returns:
            API 响应 JSON
        """
        sort_map = {
            0: "general",
            1: "time_descending",
            2: "popularity_descending",
            3: "comment_descending",
            4: "collect_descending",
        }
        sort = sort_map.get(sort_type, "general")

        api = "/api/sns/web/v1/search/notes"
        data = {
            "keyword": keyword,
            "page": page,
            "page_size": page_size,
            "search_id": generate_x_b3_traceid(21),
            "sort": "general",
            "note_type": 0,
            "ext_flags": [],
            "filters": [
                {"tags": [sort], "type": "sort_type"},
                {"tags": ["不限"], "type": "filter_note_type"},
                {"tags": ["不限"], "type": "filter_note_time"},
                {"tags": ["不限"], "type": "filter_note_range"},
                {"tags": ["不限"], "type": "filter_pos_distance"},
            ],
            "geo": "",
            "image_formats": ["jpg", "webp", "avif"],
        }

        headers, cookies, serialized_data = generate_request_params(
            self.cookies_str, api, data, "POST"
        )
        response = self._session.post(
            self.BASE_URL + api,
            headers=headers,
            data=serialized_data.encode("utf-8"),
            cookies=cookies,
            timeout=15,
        )
        res_json = response.json()

        if not res_json.get("success"):
            code = res_json.get("code", "")
            msg = res_json.get("msg", "")
            if code == 300011 or "异常" in msg:
                raise XHSCookieExpiredError(
                    f"小红书 Cookie 已被风控拦截 (code={code}): {msg}。请更换 Cookie 后重试。"
                )
            raise Exception(f"小红书搜索失败 (code={code}): {msg}")

        return res_json

    def get_note_detail(self, note_id: str, xsec_token: str = "",
                        xsec_source: str = "pc_search") -> dict:
        """
        获取笔记详情 - 直连 /api/sns/web/v1/feed
        
        Args:
            note_id: 笔记 ID
            xsec_token: 安全令牌（来自搜索结果）
            xsec_source: 来源标识
            
        Returns:
            笔记详情 JSON
        """
        api = "/api/sns/web/v1/feed"
        data = {
            "source_note_id": note_id,
            "image_formats": ["jpg", "webp", "avif"],
            "extra": {"need_body_topic": "1"},
            "xsec_source": xsec_source,
            "xsec_token": xsec_token,
        }

        headers, cookies, serialized_data = generate_request_params(
            self.cookies_str, api, data, "POST"
        )
        response = self._session.post(
            self.BASE_URL + api,
            headers=headers,
            data=serialized_data,
            cookies=cookies,
            timeout=15,
        )
        res_json = response.json()

        if not res_json.get("success"):
            code = res_json.get("code", "")
            msg = res_json.get("msg", "")
            if code == 300011 or "异常" in msg:
                raise XHSCookieExpiredError(
                    f"小红书 Cookie 已被风控拦截 (code={code}): {msg}"
                )

        return res_json


# ============ 客户端工厂 ============

def get_xhs_client() -> XhsNativeClient:
    """初始化并返回原生小红书客户端"""
    settings = get_settings()
    if not settings.xhs_cookie:
        raise XHSCookieExpiredError("小红书 Cookie 未配置，请先在前端设置页完成配置")
    cookie_str = normalize_xhs_cookie(settings.xhs_cookie)
    return XhsNativeClient(cookie_str)


# ============ 高德地理编码 ============

def _geocode_amap_raw(address: str, city: str) -> Optional[dict]:
    """纯高德 Web 服务地理编码（供 map_dispatcher 降级调用）。

    返回: {"longitude": float, "latitude": float}；失败返回 None。
    不再用固定坐标兜底，避免把景点静默标到错误城市。
    """
    settings = get_settings()
    if not settings.vite_amap_web_key:
        return None

    params = {
        "keywords": address,
        "city": city,
        "offset": 1,
        "key": settings.vite_amap_web_key,
    }
    try:
        resp = httpx.get("https://restapi.amap.com/v3/place/text", params=params, timeout=5, trust_env=False)
        data = resp.json()
        if data.get("status") == "1" and data.get("pois"):
            location = data["pois"][0]["location"]
            lon, lat = location.split(",")
            return {"longitude": float(lon), "latitude": float(lat)}
        info = str(data.get("info") or "")
        warning_key = (address, info)
        with _amap_geocode_warning_lock:
            if warning_key not in _amap_geocode_warning_keys:
                _amap_geocode_warning_keys.add(warning_key)
                logger.warning("高德地理编码无结果 address={} status={} info={}", address, data.get("status"), info)
    except Exception as e:
        logger.warning("高德地理编码查阅失败 address={} error={}", address, type(e).__name__)

    return None


def geocode_amap(address: str, city: str, *, name_zh: str = "", name_en: str = "") -> Optional[dict]:
    """兼容旧调用方，优先用景点中文名查询高德。"""
    from .map_dispatcher import geocode_unified
    return geocode_unified(address, city, address_zh=name_zh, address_en=name_en)


# ============ SSR 降级方案（备用） ============

def get_note_detail_ssr(note_id: str) -> dict:
    """通过网页抓取 SSR 状态提取笔记详情，作为原生 API 的降级备选"""
    url = f"https://www.xiaohongshu.com/explore/{note_id}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    try:
        resp = httpx.get(url, headers=headers, timeout=8, trust_env=False)
        match = re.search(r'window\.__INITIAL_STATE__=({.*?})</script>', resp.text)
        if match:
            state_json = json.loads(match.group(1).replace('undefined', 'null'))
            return state_json.get("note", {}).get("noteDetailMap", {}).get(note_id, {}).get("note", {})
    except Exception as e:
        logger.warning("SSR详情提取失败 note_id={} error={}", note_id, type(e).__name__)
    return {}


# ============ 景点搜索核心函数 ============

def _fetch_notes(city: str, keywords: str) -> list[dict]:
    try:
        client = get_xhs_client()
        result = client.search_notes(keyword=f"{city} {keywords} 旅游 景点攻略")
        notes = []
        fetched_at = datetime.now(timezone.utc).isoformat()
        for item in result.get("data", {}).get("items", [])[:4]:
            note_id = item.get("id")
            if item.get("model_type") != "note" or not note_id:
                continue
            card = item.get("note_card") or {}
            title = card.get("display_title") or card.get("title") or ""
            desc = card.get("desc") or ""
            try:
                detail = client.get_note_detail(note_id, item.get("xsec_token", ""))
                items = detail.get("data", {}).get("items", [])
                if items:
                    body = items[0].get("note_card") or {}
                    title = title or body.get("title") or ""
                    desc = body.get("desc") or desc
            except (XHSCookieExpiredError, XHSFetchError):
                raise
            except Exception:
                desc = get_note_detail_ssr(note_id).get("desc") or desc
            text = f"{title}\n{desc}".strip()
            if text:
                notes.append({"note_id": note_id, "source_kind": "xhs", "title": title or "小红书游记",
                              "text": text, "url": f"https://www.xiaohongshu.com/explore/{note_id}",
                              "fetched_at": fetched_at})
        return notes
    except (XHSCookieExpiredError, XHSFetchError):
        raise
    except Exception as exc:
        raise XHSFetchError("小红书数据抓取失败") from exc


def _format_candidates(pois: list[dict], evidence: dict) -> str:
    lines = []
    for poi in pois:
        name = poi["name"]
        item = {"name": name, "name_zh": name, "location": evidence[name]["location"],
                "duration": poi.get("recommended_duration", 120), "reason": poi.get("summary", "")}
        for key in ("category", "zone", "address", "pitfalls", "reservation_required", "reservation_tips", "tags"):
            if key in poi:
                item[key] = poi[key]
        lines.append(json.dumps(item, ensure_ascii=False))
    return "\n".join(lines)


def _merge_candidates(text: str, collected: dict, local: list[dict], evidence: dict) -> str:
    """Keep the search ranking and append new city POIs once, including later imports."""
    evidence.update(collected)
    for name, item in poi_evidence(local).items():
        if name in collected:
            cached = collected[name]
            item["location"] = item["location"] or cached.get("location")
            item["sources"] = merge_sources(cached.get("sources", []), item["sources"])
        evidence[name] = item

    # Refresh overlapping JSON lines too, so coordinates and tips match the latest evidence.
    by_name = {poi["name"]: poi for poi in local}
    lines = []
    for line in text.split("\n") if text else ():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            row = None  # Keep free-form cached text intact.
        if isinstance(row, dict) and row.get("name") in by_name:
            line = _format_candidates([by_name[row["name"]]], evidence)
        lines.append(line)
    extra = [poi for poi in local if poi["name"] not in collected]
    if extra:
        lines.append(_format_candidates(extra, evidence))
    return "\n".join(lines)


def _amap_candidates(city: str, keywords: str, evidence: dict) -> str:
    hits = get_amap_service().search_poi(f"{keywords} 景点", city)
    now = datetime.now(timezone.utc).isoformat()
    candidates = []
    for hit in hits:
        name = hit.name
        if name in evidence:
            continue
        source = {"kind": "amap", "title": f"高德地图 · {name}", "fetched_at": now,
                  "url": f"https://www.amap.com/detail/{hit.id}" if hit.id else ""}
        evidence[name] = {"name_zh": name, "sources": [source], "location": hit.location.model_dump()}
        candidates.append({"name": name, "category": hit.type or "景点", "address": hit.address})
    return _format_candidates(candidates, evidence)


def search_xhs_attractions(city: str, keywords: str, language: str = "zh", evidence: Optional[dict] = None,
                           *, repository: KnowledgeRepository | None = None) -> str:
    """提供中文候选与可核验来源。行程的目标语言由规划器统一处理。"""
    repository = repository or KnowledgeRepository()
    if evidence is None:
        evidence = {}
    evidence.clear()
    cached = repository.get_search_cache(city, keywords)
    if cached:
        return _merge_candidates(cached["response_text"], cached["evidence"], repository.list_pois(city), evidence)

    if (get_settings().xhs_cookie or "").strip():
        try:
            notes = _fetch_notes(city, keywords)
            result = ingest_notes_into_kb(city, notes, repository=repository, keywords=keywords)
            if result["pois"]:
                text = _format_candidates(result["pois"], result["evidence"])
                repository.set_search_cache(city, keywords, text, result["evidence"], ttl_days=14)
                return _merge_candidates(text, result["evidence"], repository.list_pois(city), evidence)
        except XHSCookieExpiredError:
            local = repository.list_pois(city)
            if not local:
                raise
            logger.warning("小红书 Cookie 已过期，使用本地知识库 city={}", city)
            return _merge_candidates("", {}, local, evidence)
        except (XHSFetchError, ExtractionError) as exc:
            logger.warning("小红书采集失败 city={} error={}", city, type(exc).__name__)

    local = repository.list_pois(city)
    if local:
        logger.info("小红书不可用，使用本地知识库 city={}", city)
        return _merge_candidates("", {}, local, evidence)
    logger.info("本地知识库无结果，使用高德景点搜索 city={}", city)
    return _amap_candidates(city, keywords, evidence)


# ============ 景点搜图 ============

_PHOTO_CACHE_MAXSIZE = 512
_PHOTO_CACHE_TTL_SECONDS = 6 * 3600
_PHOTO_CACHE_MISS_TTL_SECONDS = 600
_photo_cache: "OrderedDict[str, tuple[str, float]]" = OrderedDict()
_photo_cache_lock = threading.Lock()


def _photo_cache_get(keyword: str) -> Optional[str]:
    with _photo_cache_lock:
        entry = _photo_cache.get(keyword)
        if entry is None:
            return None
        url, expires_at = entry
        if time.monotonic() >= expires_at:
            del _photo_cache[keyword]
            return None
        _photo_cache.move_to_end(keyword)
        return url


def _photo_cache_put(keyword: str, url: str) -> None:
    ttl = _PHOTO_CACHE_TTL_SECONDS if url else _PHOTO_CACHE_MISS_TTL_SECONDS
    with _photo_cache_lock:
        _photo_cache[keyword] = (url, time.monotonic() + ttl)
        _photo_cache.move_to_end(keyword)
        while len(_photo_cache) > _PHOTO_CACHE_MAXSIZE:
            _photo_cache.popitem(last=False)


def get_xhs_photo_sync(keyword: str) -> str:
    """带缓存的景点图片查询入口。"""
    cached = _photo_cache_get(keyword)
    if cached is not None:
        return cached

    url = _fetch_xhs_photo(keyword)
    _photo_cache_put(keyword, url)
    return url


def _fetch_xhs_photo(keyword: str) -> str:
    """根据关键词从小红书搜索一张首图URL

    使用原生签名客户端搜索最新帖子，然后通过原生 API 或 SSR 抓取首张图片。
    """
    try:
        client = get_xhs_client()

        # 搜图时强制按"最新"排序，避开综合高赞的含文字攻略图
        res_json = client.search_notes(keyword=keyword, sort_type=1)
        items = res_json.get("data", {}).get("items", [])

        target_note_id = None
        target_xsec_token = ""
        for note in items:
            if note.get("model_type") == "note":
                target_note_id = note.get("id")
                target_xsec_token = note.get("xsec_token", "")
                break

        if not target_note_id:
            return ""

        # 方案 A: 通过原生 API 获取笔记详情和图片
        try:
            detail_res = client.get_note_detail(
                target_note_id, target_xsec_token
            )
            detail_items = detail_res.get("data", {}).get("items", [])
            if detail_items:
                note_card = detail_items[0].get("note_card", {})
                image_list = note_card.get("image_list", [])
                if image_list:
                    # 取第一张图的 URL
                    first_img = image_list[0]
                    # 优先 info_list 中的高清图
                    info_list = first_img.get("info_list", [])
                    if len(info_list) > 1:
                        return info_list[1].get("url", "")
                    elif info_list:
                        return info_list[0].get("url", "")
                    # 降级到其他字段
                    return (
                        first_img.get("url_default", "")
                        or first_img.get("url_pre", "")
                        or first_img.get("url", "")
                    )
        except Exception:
            pass

        # 方案 B: 降级到 SSR 抓取
        url = f"https://www.xiaohongshu.com/explore/{target_note_id}"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        resp = httpx.get(url, headers=headers, timeout=10, trust_env=False)

        match = re.search(r'window\.__INITIAL_STATE__=({.*?})</script>', resp.text)
        if match:
            state_json_str = match.group(1).replace("undefined", "null")
            state_json = json.loads(state_json_str)
            note_data = (
                state_json.get("note", {})
                .get("noteDetailMap", {})
                .get(target_note_id, {})
                .get("note", {})
            )
            img_list = note_data.get("imageList", [])
            if img_list:
                first_img = (
                    img_list[0].get("urlDefault")
                    or img_list[0].get("urlPattern")
                    or img_list[0].get("url")
                )
                if first_img:
                    return first_img

    except Exception as e:
        logger.warning("小红书单图抓取失败 error={}", type(e).__name__)
    return ""


async def get_photo_from_xhs(keyword: str) -> str:
    """供异步环境调用的小红书图片搜索API"""
    import asyncio
    return await asyncio.to_thread(get_xhs_photo_sync, keyword)
