"""使用独立的本机浏览器配置，让用户自行完成小红书登录。"""

import asyncio
import inspect
import re
import sys
from contextlib import suppress
from pathlib import Path
from threading import Event
from uuid import uuid4

from ..agents.trip_planner_agent import reset_trip_planner_agent
from ..config import update_runtime_settings
from ..storage.database import DATA_DIR
from . import xhs_service
from .xhs_sign.sign_util import trans_cookies

_WAITING = "请在弹出的浏览器窗口中扫码登录小红书，登录成功后将自动保存…"
_CLOSED = "已关闭登录窗口，本次更新已取消。"
_TIMEOUT = "等待扫码登录超时（3 分钟），请重新点击「一键扫码更新」。"
_ORIGINS = ["https://www.xiaohongshu.com", "https://edith.xiaohongshu.com"]


def _validation_message(result: tuple) -> str:
    # 上游错误文本可能含请求信息，只展示数字错误码和本地提示。
    match = re.search(r"\bcode=(-?\d{1,9})\b", str(result[-1]))
    code = f"（错误码 {match[1]}）" if match else ""
    reason = result[1] if len(result) > 2 else "error"
    if reason == "expired":
        return f"小红书未接受当前登录状态{code}。请在弹窗内完成登录或平台验证，再点「重新验证」。"
    return f"已检测到登录信息，但攻略搜索验证失败{code}。请检查网络或平台提示后重新验证。"


def find_system_browser() -> tuple[str | None, str | None]:
    for channel, path in (
        ("msedge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        ("msedge", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        ("chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        ("chrome", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ):
        if Path(path).is_file():
            return channel, path
    return ("msedge" if sys.platform == "win32" else "chrome"), None


def cookies_to_header(cookies: list[dict]) -> str:
    pairs = {}
    for cookie in cookies:
        domain = cookie.get("domain", "").lstrip(".").lower()
        if domain != "xiaohongshu.com" and not domain.endswith(".xiaohongshu.com"):
            continue
        name = cookie.get("name")
        if name and not pairs.get(name):
            pairs[name] = cookie.get("value") or ""
    return "; ".join(f"{name}={value}" for name, value in pairs.items())


def auth_fingerprint(cookie_str: str) -> tuple[str, str]:
    cookies = trans_cookies(cookie_str)
    return cookies.get("a1", ""), cookies.get("web_session", "")


async def validate_xhs_cookie(cookie_str: str | None = None) -> tuple[bool, str] | tuple[bool, str, str]:
    """扫码时只验证候选值，手动检测和导入时使用已保存的配置。"""
    try:
        if cookie_str is None:
            if not (xhs_service.get_settings().xhs_cookie or "").strip():
                return False, "unconfigured", "尚未配置小红书 Cookie，请填写并保存设置。"
            client = xhs_service.get_xhs_client()
        else:
            client = xhs_service.XhsNativeClient(cookie_str)
        await asyncio.to_thread(client.search_notes, keyword="旅游攻略", page_size=1)
        return True, "小红书 Cookie 有效，可正常搜索攻略"
    except xhs_service.XHSCookieExpiredError as exc:
        return False, "expired", str(exc) or "小红书登录已过期，请更新 Cookie。"
    except xhs_service.XHSFetchError as exc:
        return False, "error", str(exc) or "小红书搜索失败，请稍后重试。"
    except Exception:
        return False, "error", "检测失败，请检查网络和 Cookie 格式后重试。"


def save_xhs_cookie(cookie_str: str) -> dict:
    masked = update_runtime_settings({"xhs_cookie": cookie_str})
    xhs_service.clear_xhs_photo_cache()
    reset_trip_planner_agent()
    return masked


async def _launch_browser(profile_dir: Path | None):
    from playwright.async_api import async_playwright

    channel, path = find_system_browser()
    # 驱动启动中取消时也要拿到 stop 句柄，避免留下 Node 子进程。
    startup = asyncio.create_task(async_playwright().start())
    try:
        playwright = await asyncio.shield(startup)
    except asyncio.CancelledError:
        with suppress(Exception):
            playwright = await startup
            await playwright.stop()
        raise
    try:
        context = await playwright.chromium.launch_persistent_context(
            # 空字符串让 Playwright 创建临时目录，换号时不读取原登录态。
            user_data_dir=str(profile_dir) if profile_dir is not None else "",
            headless=False, channel=channel, executable_path=path,
        )
        return context, playwright
    except BaseException:
        await playwright.stop()
        raise


def _window_closed(context) -> bool:
    # 较旧版本的 Playwright 没有 BrowserContext.is_closed()。
    is_closed = getattr(context, "is_closed", None)
    return not context.pages or (callable(is_closed) and is_closed() is True)


class XhsLoginManager:
    """一次只打开一个窗口。注入的异步 launcher 可返回 context 或 (context, playwright)。"""

    def __init__(self, profile_dir: Path = DATA_DIR / "xhs_browser_profile",
                 poll_interval: float = 2.0, timeout_seconds: float = 180.0,
                 browser_launcher=_launch_browser, validator=validate_xhs_cookie, on_save=save_xhs_cookie):
        self.profile_dir = profile_dir
        self._switch_account = False
        self.poll_interval = poll_interval
        self.timeout_seconds = timeout_seconds
        self.browser_launcher = browser_launcher
        self.validator = validator
        self.on_save = on_save
        self.session_id = ""
        self._state = ("idle", "")
        self.settings = None
        self._task = None
        self._worker = None
        self._cancel_event = Event()
        self._retry_event = Event()
        self._last_validation_error = ""
        self._context = None

    def status(self) -> dict:
        status, message = self._state
        return {"session_id": self.session_id, "status": status, "message": message,
                "can_retry": status == "waiting_login" and bool(self._last_validation_error),
                "valid": status == "completed", "settings": self.settings}

    def retry(self, session_id: str) -> dict:
        if session_id != self.session_id:
            raise ValueError("扫码窗口已变更，请重新打开设置。")
        if self.status()["can_retry"] and not self._cancel_event.is_set():
            self._retry_event.set()
            return {**self.status(), "status": "verifying", "can_retry": False,
                    "message": "正在重新验证当前窗口的登录状态…"}
        return self.status()

    async def start(self, *, switch_account: bool = False) -> dict:
        if self._task and not self._task.done():
            if switch_account != self._switch_account:
                raise ValueError("已有扫码窗口，请先取消当前登录再切换方式。")
            return self.status()
        self._switch_account = switch_account
        self.session_id = uuid4().hex
        self.settings = None
        self._state = ("launching", "正在打开本机浏览器…")
        self._cancel_event.clear()
        self._retry_event.clear()
        self._last_validation_error = ""
        self._task = asyncio.create_task(self._run())
        return self.status()

    async def cancel(self) -> dict:
        if self._task and not self._task.done():
            if not self._cancel_event.is_set():
                self._cancel_event.set()
                worker = self._worker
                if worker:
                    # Windows 热重载下浏览器可能位于另一个事件循环。
                    with suppress(RuntimeError):  # 清理完成后工作循环可能已关闭
                        worker.get_loop().call_soon_threadsafe(self._interrupt, worker)
            await asyncio.shield(self._task)
        return self.status()

    def _interrupt(self, worker):
        if worker is self._worker:
            worker.cancel()

    def _run_on_windows(self):
        # Uvicorn 热重载使用 SelectorEventLoop，不支持 Playwright 的子进程管道。
        with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
            return runner.run(self._browser_session())

    async def _run(self):
        try:
            if (self.browser_launcher is _launch_browser and sys.platform == "win32"
                    and isinstance(asyncio.get_running_loop(), asyncio.SelectorEventLoop)):
                cookie = await asyncio.to_thread(self._run_on_windows)
            else:
                cookie = await self._browser_session()
            if self._cancel_event.is_set():
                self._state = ("cancelled", "已取消登录。")
            elif cookie:
                saved = self.on_save(cookie)
                self.settings = await saved if inspect.isawaitable(saved) else saved
                self._state = ("completed", "小红书 Cookie 已自动更新并验证有效！")
        except asyncio.CancelledError:
            self._state = ("cancelled", "已取消登录。")
        except Exception:
            if self._state[0] == "launching":
                self._state = ("failed", "无法启动登录浏览器，请确认本机已安装 Edge 或 Chrome，且登录窗口未被占用。")
            else:
                self._state = ("failed", "更新小红书 Cookie 失败，请重新扫码或使用剪贴板智能导入。")

    async def _browser_session(self):
        from playwright.async_api import TimeoutError as NavigationTimeout

        playwright = None
        self._worker = asyncio.current_task()
        try:
            if self._cancel_event.is_set():
                return
            profile = None if self._switch_account else self.profile_dir
            if profile is not None:
                profile.mkdir(parents=True, exist_ok=True)
            launched = await self.browser_launcher(profile)
            if isinstance(launched, tuple):
                self._context, playwright = launched
            else:
                self._context = launched
            context = self._context
            page = context.pages[0] if context.pages else await context.new_page()
            with suppress(NavigationTimeout, TimeoutError):
                await page.goto(_ORIGINS[0] + "/explore", wait_until="domcontentloaded")
            try:
                async with asyncio.timeout(self.timeout_seconds):
                    return await self._wait_for_login(context)
            except TimeoutError:
                if self._last_validation_error:
                    detail = self._last_validation_error.split("。")[0]
                    self._state = ("failed", f"{detail}。扫码窗口已超时，原配置未更改。")
                else:
                    self._state = ("failed", _TIMEOUT)
        except Exception as exc:
            if self._context and (_window_closed(self._context) or "has been closed" in str(exc)):
                self._state = ("cancelled", _CLOSED)
            else:
                raise
        finally:
            self._worker = None
            if self._context:
                with suppress(Exception):
                    await self._context.close()
                self._context = None
            if playwright:
                with suppress(Exception):
                    await playwright.stop()

    async def _wait_for_login(self, context):
        last_checked = None
        while not self._cancel_event.is_set():
            if _window_closed(context):
                self._state = ("cancelled", _CLOSED)
                return
            cookie = cookies_to_header(await context.cookies(_ORIGINS))
            fp = auth_fingerprint(cookie)
            if not all(fp):
                last_checked = None
                self._last_validation_error = ""
                self._retry_event.clear()
            elif fp != last_checked or self._retry_event.is_set():
                last_checked = fp
                self._retry_event.clear()
                self._state = ("verifying", "已检测到登录信息，正在验证攻略搜索是否可用…")
                # 扫码确认后浏览器可能仍在写入会话，使用最新的一组信息验证。
                if self._switch_account:
                    await asyncio.sleep(min(self.poll_interval, 1.0))
                    if _window_closed(context):
                        self._state = ("cancelled", _CLOSED)
                        return
                    cookie = cookies_to_header(await context.cookies(_ORIGINS))
                    if auth_fingerprint(cookie) != fp:
                        continue
                result = await self.validator(cookie)
                if _window_closed(context):
                    self._state = ("cancelled", _CLOSED)
                    return
                if result[0]:
                    return cookie
                self._last_validation_error = _validation_message(result)
            self._state = ("waiting_login", self._last_validation_error or _WAITING)
            await asyncio.sleep(self.poll_interval)


xhs_login_manager = XhsLoginManager()
