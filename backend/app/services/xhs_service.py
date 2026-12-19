"""小红书搜索服务 - 基于 Spider_XHS 原生签名引擎

彻底替换第三方 xhs 库，使用本地 JS 签名 + 直连 edith.xiaohongshu.com API，
解决 300011 账号异常风控误杀问题。
"""

import json
import re
import shlex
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
from ..planner.candidates import amap_evidence, is_attraction_poi
from .amap_service import get_amap_service, parse_place_pois
from .knowledge_ingestion import ExtractionError, ingest_notes_into_kb, poi_evidence
from .xhs_sign.sign_util import generate_request_params, generate_x_b3_traceid, trans_cookies

_amap_geocode_warning_lock = threading.Lock()
_amap_geocode_warning_keys: set[tuple[str, str]] = set()


class XHSCookieExpiredError(Exception):
    """小红书 Cookie 过期致命异常，用于向前端报警"""
    pass


class XHSFetchError(Exception):
    """小红书普通抓取异常；区别于 Cookie 过期/风控。"""
    pass


def _is_cookie_expired_response(code, msg) -> bool:
    return code in (-100, "-100", 300011, "300011", 300012, "300012", 401, "401") or any(
        word in str(msg).lower() for word in ("登录", "过期", "异常", "未登录", "cookie", "认证")
    )


class CityEvidence(dict):
    """城市采集提示独立于按景点名索引的证据，不写入搜索缓存。"""

    notice = ""
    geocoder = None
    search_poi = None
    usage = None


# ============ Cookie 处理 ============

def _curl_cookie(command: str) -> str:
    """只解析参数，绝不执行剪贴板命令或读取 -b 指向的文件。"""
    command = re.sub(r"[\\^\x60][ \t]*\r?\n", " ", command)
    if '^"' in command or re.search(r'\^[&^%]', command):
        command = re.sub(r'\^(["&^%|<>])', r'\1', command)
    command = re.sub(r"(?<=\s)\$'", "'", command.replace('\x60"', '"'))
    try:
        args = iter(shlex.split(command))
        values = []
        for arg in args:
            flag, sep, value = arg.partition("=")
            if flag not in ("-H", "--header", "-b", "--cookie"):
                continue
            if not sep:
                value = next(args, "")
            if flag in ("-H", "--header"):
                key, colon, value = value.partition(":")
                if not colon or key.strip().lower() != "cookie":
                    continue
            if "=" in value:
                values.append(value.strip())
        return "; ".join(values)
    except ValueError:
        return ""


def normalize_xhs_cookie(raw: str) -> str:
    """从 Cookie-Editor、请求头或复制的 cURL 中提取单行 Cookie。"""
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    if text.startswith(("[", "{")):
        try:
            items = json.loads(text)
        except json.JSONDecodeError:
            return ""
        if isinstance(items, dict):
            items = [items]
        text = "; ".join(
            f"{item['name']}={item['value']}" for item in items
            if isinstance(item, dict) and item.get("name") and item.get("value") is not None
        )
    elif re.match(r"(?i)^(?:curl(?:\.exe)?\s|(?:-H|-b|--header|--cookie)[ =])", text):
        text = _curl_cookie(text)
    else:
        header = re.search(r"(?im)^[ \t]*cookie[ \t]*:[ \t]*(?:\r?\n[ \t]*)?([^\r\n]*)", text)
        if header:
            text = header.group(1)

    if any(char in text for char in ("\r", "\n", "\0", "•")):
        return ""
    pairs = []
    for part in text.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key.strip():
            pairs.append(f"{key.strip()}={value.strip()}")
    return "; ".join(pairs)


def has_required_xhs_cookie_fields(cookie_str: str) -> bool:
    cookies = trans_cookies(cookie_str)
    return bool(cookies.get("a1") and cookies.get("web_session"))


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

    def _checked_response(self, response: requests.Response, action: str) -> dict:
        try:
            result = response.json()
        except ValueError:
            result = {}
        if not isinstance(result, dict):
            result = {}
        status = getattr(response, "status_code", None)
        code = result.get("code", status)
        if result.get("success") and status != 401 and not _is_cookie_expired_response(code, ""):
            return result
        msg = str(result.get("msg") or result.get("message") or "响应无效")
        expired = status == 401 or _is_cookie_expired_response(code, msg)
        # Upstream errors can echo request headers. Never log credentials.
        for pair in self.cookies_str.split(";"):
            value = pair.partition("=")[2].strip() or pair.strip()
            if value:
                msg = msg.replace(value, "***")
        logger.warning("小红书{}失败 code={} msg={}", action, code, msg)
        if expired:
            raise XHSCookieExpiredError(
                f"小红书登录已过期或风控拦截 (code={code}): {msg}。请在右上角「设置」中更新小红书 Cookie。"
            )
        raise XHSFetchError(f"小红书{action}失败 (code={code}): {msg}")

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
        return self._checked_response(response, "搜索")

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
        return self._checked_response(response, "获取笔记详情")


# ============ 客户端工厂 ============

def get_xhs_client() -> XhsNativeClient:
    """初始化并返回原生小红书客户端"""
    settings = get_settings()
    if not (settings.xhs_cookie or "").strip():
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
        pois = parse_place_pois(data) if data.get("status") == "1" else []
        if pois:
            return pois[0].location.model_dump()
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

def _fetch_notes(city: str, keywords: str, *, limit: int = 4, preview: bool = False) -> list[dict]:
    try:
        client = get_xhs_client()
        query = f"{city} {keywords} 旅游 " + ("攻略" if preview else "景点攻略")
        result = client.search_notes(keyword=query)
        notes = []
        seen = set()
        fetched_at = datetime.now(timezone.utc).isoformat()
        for item in result.get("data", {}).get("items", []):
            if len(seen) >= limit:
                break
            note_id = item.get("id")
            if item.get("model_type") != "note" or not note_id or note_id in seen:
                continue
            seen.add(note_id)
            card = item.get("note_card") or {}
            try:
                detail = client.get_note_detail(note_id, item.get("xsec_token", ""))
                items = detail.get("data", {}).get("items", [])
                body = (items[0].get("note_card") if items else None) or {}
                if not body.get("desc") and not card.get("desc"):
                    body = {**body, **get_note_detail_ssr(note_id)}
            except (XHSCookieExpiredError, XHSFetchError):
                raise
            except Exception as exc:
                logger.warning("小红书详情请求失败 note_id={} error={}", note_id, type(exc).__name__)
                body = get_note_detail_ssr(note_id)
                if not body and not card.get("desc"):
                    raise XHSFetchError("小红书笔记详情获取失败，请稍后重试") from exc
            title = card.get("display_title") or card.get("title") or body.get("title") or ""
            desc = body.get("desc") or card.get("desc") or ""
            text = f"{title}\n{desc}".strip()
            if text:
                note = {"note_id": note_id, "title": title or "小红书游记", "text": text,
                        "url": f"https://www.xiaohongshu.com/explore/{note_id}", "fetched_at": fetched_at}
                if preview:
                    user = card.get("user") or body.get("user") or {}
                    stats = card.get("interact_info") or body.get("interact_info") or {}
                    cover = card.get("cover") or {}
                    note.update(excerpt=text[:180], author=user.get("nickname") or user.get("nick_name") or "",
                                likes=stats.get("liked_count", ""),
                                cover_url=cover.get("url_default") or cover.get("url") or "")
                notes.append(note)
        return notes
    except (XHSCookieExpiredError, XHSFetchError):
        raise
    except Exception as exc:
        logger.warning("小红书数据抓取失败 error={}", type(exc).__name__)
        raise XHSFetchError("小红书数据抓取失败，请检查网络或稍后重试") from exc


def preview_xhs_notes(city: str, keywords: str = "景点", *, limit: int = 8,
                      repository: KnowledgeRepository | None = None) -> list[dict]:
    notes = _fetch_notes(city, keywords, limit=min(max(limit, 1), 12), preview=True)
    for note in notes:
        note["already_imported"] = repository.has_note(note["note_id"]) if repository is not None else False
    return notes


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
    search = getattr(evidence, "search_poi", None) or get_amap_service().search_poi
    hits = search(f"{keywords} 景点", city)
    now = datetime.now(timezone.utc).isoformat()
    candidates = []
    for hit in hits:
        name = hit.name
        if name in evidence or not is_attraction_poi(hit, allow_shopping="购物" in keywords):
            continue
        evidence[name] = amap_evidence(hit, now)
        candidates.append({"name": name, "category": hit.type or "景点", "address": hit.address})
    return _format_candidates(candidates, evidence)


def search_xhs_attractions(city: str, keywords: str, language: str = "zh", evidence: Optional[dict] = None,
                           *, repository: KnowledgeRepository | None = None) -> str:
    """提供中文候选与可核验来源。行程的目标语言由规划器统一处理。"""
    repository = repository or KnowledgeRepository()
    if evidence is None:
        evidence = {}
    evidence.clear()
    if isinstance(evidence, CityEvidence):
        evidence.notice = ""
    cached = repository.get_search_cache(city, keywords)
    if cached:
        return _merge_candidates(cached["response_text"], cached["evidence"], repository.list_pois(city), evidence)

    failure = ""
    if (get_settings().xhs_cookie or "").strip():
        try:
            notes = _fetch_notes(city, keywords)
            result = ingest_notes_into_kb(city, notes, repository=repository, keywords=keywords, lightweight=True,
                                          geocoder=getattr(evidence, "geocoder", None),
                                          on_response=getattr(evidence, "usage", None))
            if result["pois"]:
                text = _format_candidates(result["pois"], result["evidence"])
                repository.set_search_cache(city, keywords, text, result["evidence"], ttl_days=14)
                return _merge_candidates(text, result["evidence"], repository.list_pois(city), evidence)
        except XHSCookieExpiredError as exc:
            local = repository.list_pois(city)
            if not local:
                raise
            logger.warning("小红书 Cookie 已过期，使用本地知识库 city={} error={}", city, exc)
            if isinstance(evidence, CityEvidence):
                evidence.notice = f"{city}：小红书登录已过期或被拦截，已使用本地知识库。可在设置中更新 Cookie。"
            return _merge_candidates("", {}, local, evidence)
        except (XHSFetchError, ExtractionError) as exc:
            logger.warning("小红书采集失败 city={} error={}", city, exc)
            failure = "小红书抓取失败" if isinstance(exc, XHSFetchError) else "小红书攻略提取失败"

    local = repository.list_pois(city)
    if failure and isinstance(evidence, CityEvidence):
        evidence.notice = f"{city}：{failure}，" + ("已使用本地知识库。" if local else "已改用高德搜索景点。")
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


def clear_xhs_photo_cache() -> None:
    with _photo_cache_lock:
        _photo_cache.clear()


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
            logger.info("小红书搜图无候选 code={} msg={}", res_json.get("code"), "未找到笔记")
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
        except XHSCookieExpiredError:
            raise
        except XHSFetchError as exc:
            logger.warning("小红书单图详情失败 error={}", exc)
        except Exception as exc:
            logger.warning("小红书单图详情失败 error={}", type(exc).__name__)

        # 方案 B: 降级到 SSR 抓取
        images = get_note_detail_ssr(target_note_id).get("imageList") or []
        if images:
            first = images[0]
            return first.get("urlDefault") or first.get("urlPattern") or first.get("url") or ""
        logger.info("小红书单图无可用图片 note_id={}", target_note_id)

    except (XHSCookieExpiredError, XHSFetchError) as exc:
        logger.warning("小红书单图抓取失败 error={}", exc)
    except Exception as e:
        logger.warning("小红书单图抓取失败 error={}", type(e).__name__)
    return ""


async def get_photo_from_xhs(keyword: str) -> str:
    """供异步环境调用的小红书图片搜索API"""
    import asyncio
    return await asyncio.to_thread(get_xhs_photo_sync, keyword)
