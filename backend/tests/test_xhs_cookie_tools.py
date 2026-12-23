"""离线测试。所有浏览器、搜索请求和运行时文件均隔离。"""

import asyncio
import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.api.routes import settings
from app.services import xhs_login_service as login, xhs_service as xhs
from test_domestic_planning import temporary_storage


COOKIE = "a1=device; web_session=new=="
MASKED = {"xhs_cookie": "a1=d••••••••ew=="}


def cookies(session="new=="):
    return [{"domain": ".xiaohongshu.com", "name": "a1", "value": "device"},
            {"domain": "www.xiaohongshu.com", "name": "web_session", "value": session}]


def fake_context():
    context = Mock(pages=[Mock(goto=AsyncMock())], close=AsyncMock())
    context.cookies = AsyncMock(return_value=[])
    return context


class CookieParsingTests(unittest.TestCase):
    def test_clipboard_formats(self):
        for raw in (
            COOKIE, "Cookie: " + COOKIE, "a1=device;web_session=new==;",
            "GET / HTTP/2\r\nHost: example.org\r\ncookie: " + COOKIE + "\r\nAccept: */*",
            "curl 'https://example.org' \\\n -H 'cookie: " + COOKIE + "' -H 'Accept: */*'",
            "curl -H 'Referer: example.org' -b '" + COOKIE + "' --compressed",
            "curl --header $'Cookie: " + COOKIE + "'",
            'curl ^"https://example.org^" ^\r\n  -H ^"Cookie: ' + COOKIE + '^" ^\n --compressed',
            'curl.exe https://example.org \x60\r\n --cookie "' + COOKIE + '"',
            'curl.exe https://example.org \x60\n -H \x60"Cookie: ' + COOKIE + '\x60"',
            'curl --header "Cookie: ' + COOKIE + '" --data-raw "a1=wrong"',
            json.dumps(cookies()),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(xhs.normalize_xhs_cookie(raw), COOKIE)
        self.assertEqual(xhs.normalize_xhs_cookie(json.dumps(cookies()[0])), "a1=device")
        self.assertEqual(xhs.normalize_xhs_cookie('curl -b ^"a1=d^&e^^f; web_session=^%2B^"'),
                         "a1=d&e^f; web_session=%2B")

    def test_fields_and_domain_filter(self):
        self.assertTrue(xhs.has_required_xhs_cookie_fields(COOKIE))
        for value in ("", "a1=device", "a1= ; web_session=value", "a1=device; web_session="):
            self.assertFalse(xhs.has_required_xhs_cookie_fields(value))
        self.assertEqual(login.cookies_to_header([
            {"domain": "notxiaohongshu.com", "name": "token", "value": "unrelated"},
            {"domain": "xiaohongshu.com", "name": "a1", "value": ""},
            *cookies(), *cookies(""),
        ]), COOKIE)
        self.assertEqual(login.auth_fingerprint(COOKIE), ("device", "new=="))

    def test_system_browser_preference_and_fallback(self):
        with patch.object(login.Path, "is_file", return_value=True):
            self.assertEqual(login.find_system_browser(), (
                "msedge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
        with patch.object(login.Path, "is_file", side_effect=[False, False, True]):
            self.assertEqual(login.find_system_browser(), (
                "chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
        with patch.object(login.Path, "is_file", return_value=False):
            self.assertEqual(login.find_system_browser(), ("msedge" if sys.platform == "win32" else "chrome", None))


class LoginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.profile = self.enterContext(temporary_storage()) / "profile"
        self.context = fake_context()
        self.playwright = Mock(stop=AsyncMock())
        self.launch = AsyncMock(return_value=(self.context, self.playwright))
        self.save = Mock(return_value=MASKED)
        self.validate = AsyncMock(return_value=(True, "有效"))
        self.manager = login.XhsLoginManager(
            self.profile, poll_interval=0.01, timeout_seconds=2, browser_launcher=self.launch,
            validator=self.validate, on_save=self.save,
        )
        self.addAsyncCleanup(self.manager.cancel)

    async def finish(self):
        await asyncio.wait_for(self.manager._task, timeout=3)
        self.context.close.assert_awaited_once()
        self.playwright.stop.assert_awaited_once()
        return self.manager.status()

    async def wait_for_poll(self, count):
        async with asyncio.timeout(2):
            while self.context.cookies.await_count < count:
                await asyncio.sleep(0.005)

    async def test_auto_renew_and_single_session(self):
        self.assertFalse(self.profile.exists())
        self.context.cookies.return_value = cookies()
        initial = await self.manager.start()
        self.assertEqual(initial["status"], "launching")
        self.assertEqual(await self.manager.start(), initial)
        result = await self.finish()
        self.launch.assert_awaited_once_with(self.profile)
        self.assertTrue(self.profile.is_dir())
        self.context.pages[0].goto.assert_awaited_once_with(
            "https://www.xiaohongshu.com/explore", wait_until="domcontentloaded")
        self.context.cookies.assert_awaited_once_with(
            ["https://www.xiaohongshu.com", "https://edith.xiaohongshu.com"])
        self.validate.assert_awaited_once_with(COOKIE)
        self.save.assert_called_once_with(COOKIE)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["valid"])
        self.assertEqual(result["settings"], MASKED)
        self.assertNotIn(COOKIE, str(result))

    async def test_switch_account_avoids_saved_profile(self):
        await self.manager.start(switch_account=True)
        await self.wait_for_poll(1)
        self.launch.assert_awaited_once_with(None)
        self.assertFalse(self.profile.exists())
        self.save.assert_not_called()
        self.context.cookies.return_value = cookies()
        self.assertEqual((await self.finish())["status"], "completed")
        self.validate.assert_awaited_once_with(COOKIE)
        self.save.assert_called_once_with(COOKIE)

    async def test_stale_profile_checks_once_until_user_logs_in(self):
        self.context.pages[0].goto.side_effect = TimeoutError()
        self.context.cookies.return_value = cookies("stale")
        self.validate.side_effect = [(False, "expired", "已过期"), (True, "有效")]
        await self.manager.start()
        await self.wait_for_poll(2)
        self.assertEqual(self.manager.status()["status"], "waiting_login")
        self.save.assert_not_called()
        self.context.cookies.return_value = cookies()
        self.assertEqual((await self.finish())["status"], "completed")
        self.assertEqual(self.validate.await_args_list, [call("a1=device; web_session=stale"), call(COOKIE)])
        self.save.assert_called_once_with(COOKIE)

    async def test_retry_same_session_after_search_failure(self):
        self.context.cookies.return_value = cookies()
        self.validate.side_effect = [(False, "error", f"(code=502) {COOKIE}"), (True, "有效")]
        started = await self.manager.start(switch_account=True)
        await self.wait_for_poll(4)
        failure = self.manager.status()
        self.assertTrue(failure["can_retry"])
        self.assertIn("502", failure["message"])
        self.assertNotIn(COOKIE, str(failure))
        self.validate.assert_awaited_once()
        self.save.assert_not_called()
        with self.assertRaises(ValueError):
            self.manager.retry("old-session")
        self.manager.retry(started["session_id"])
        self.assertEqual((await self.finish())["status"], "completed")
        self.assertEqual(self.validate.await_count, 2)
        self.save.assert_called_once_with(COOKIE)

    async def test_failed_validation_timeout_does_not_look_like_missing_scan(self):
        self.context.cookies.return_value = cookies()
        self.manager.timeout_seconds = 0.1
        self.validate.return_value = (False, "expired", "code=-100")
        await self.manager.start()
        result = await self.finish()
        self.assertIn("-100", result["message"])
        self.assertIn("原配置未更改", result["message"])
        self.assertFalse(result["can_retry"])
        self.save.assert_not_called()

    async def test_cancel_during_wait(self):
        self.manager.poll_interval = 60
        await self.manager.start()
        await self.wait_for_poll(1)
        self.assertEqual((await asyncio.wait_for(self.manager.cancel(), 1))["status"], "cancelled")
        await self.finish()
        self.save.assert_not_called()

    async def test_cancel_during_verification(self):
        started = asyncio.Event()

        async def verify(_):
            started.set()
            await asyncio.Event().wait()

        self.context.cookies.return_value = cookies()
        self.manager.validator = verify
        await self.manager.start()
        await asyncio.wait_for(started.wait(), 2)
        self.assertEqual(self.manager.status()["status"], "verifying")
        await self.manager.cancel()
        self.assertEqual((await self.finish())["status"], "cancelled")
        self.save.assert_not_called()

    async def test_window_closed(self):
        await self.manager.start()
        await self.wait_for_poll(1)
        self.context.pages.clear()
        result = await self.finish()
        self.assertEqual(result["status"], "cancelled")
        self.assertIn("已关闭登录窗口", result["message"])
        self.save.assert_not_called()

    async def test_timeout(self):
        self.manager.timeout_seconds = 0.02
        await self.manager.start()
        result = await self.finish()
        self.assertEqual(result["status"], "failed")
        self.assertIn("超时", result["message"])
        self.save.assert_not_called()

    async def test_launch_failure(self):
        self.launch.side_effect = OSError("private path")
        await self.manager.start()
        await self.manager._task
        result = self.manager.status()
        self.assertEqual(result["status"], "failed")
        self.assertIn("浏览器", result["message"])
        self.assertNotIn("private", result["message"])

    async def test_system_browser_launch_options_and_driver_cleanup(self):
        driver = Mock(start=AsyncMock(return_value=self.playwright))
        launch = AsyncMock(side_effect=OSError())
        self.playwright.chromium.launch_persistent_context = launch
        with patch("playwright.async_api.async_playwright", return_value=driver), \
                patch.object(login, "find_system_browser", return_value=("msedge", "test.exe")):
            with self.assertRaises(OSError):
                await login._launch_browser(self.profile)
        launch.assert_awaited_once_with(user_data_dir=str(self.profile), headless=False,
                                        channel="msedge", executable_path="test.exe")
        self.playwright.stop.assert_awaited_once()

    async def test_cancel_while_driver_starts(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed_start():
            started.set()
            await release.wait()
            return self.playwright

        driver = Mock(start=delayed_start)
        with patch("playwright.async_api.async_playwright", return_value=driver):
            task = asyncio.create_task(login._launch_browser(self.profile))
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.playwright.stop.assert_awaited_once()
        self.playwright.chromium.launch_persistent_context.assert_not_called()


@unittest.skipUnless(sys.platform == "win32", "Windows 热重载专用")
class WindowsReloadTests(unittest.TestCase):
    def test_selector_loop_uses_proactor_and_cancels_cleanly(self):
        profile = self.enterContext(temporary_storage()) / "profile"
        context = fake_context()
        playwright = Mock(stop=AsyncMock())
        loops = []

        async def launch(**kwargs):
            loops.append(asyncio.get_running_loop())
            return context

        playwright.chromium.launch_persistent_context = launch
        driver = Mock(start=AsyncMock(return_value=playwright))
        manager = login.XhsLoginManager(profile, poll_interval=60)

        async def run():
            await manager.start()
            try:
                async with asyncio.timeout(3):
                    while manager.status()["status"] == "launching":
                        await asyncio.sleep(0.01)
                self.assertEqual(manager.status()["status"], "waiting_login")
            finally:
                await manager.cancel()
            self.assertEqual(manager.status()["status"], "cancelled")

        with patch("playwright.async_api.async_playwright", return_value=driver), \
                asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            runner.run(run())
        self.assertIsInstance(loops[0], asyncio.ProactorEventLoop)
        self.assertTrue(loops[0].is_closed())
        context.close.assert_awaited_once()
        playwright.stop.assert_awaited_once()


class XhsSettingsRoutesTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(temporary_storage())
        self.runtime = root / "runtime_settings.json"
        self.enterContext(patch.dict(os.environ, APP_DB_PATH=str(root / "test.db")))
        self.enterContext(patch.multiple(config, _RUNTIME_SETTINGS_FILE=self.runtime, _runtime_overrides={},
                                         settings=config.settings.model_copy(deep=True)))
        self.client_factory = self.enterContext(patch.object(xhs, "get_xhs_client"))
        self.search = self.client_factory.return_value.search_notes
        self.reset = self.enterContext(patch.object(login, "reset_trip_planner_agent"))
        self.clear = self.enterContext(patch.object(xhs, "clear_xhs_photo_cache"))
        self.context = fake_context()
        manager = login.XhsLoginManager(root / "profile", browser_launcher=AsyncMock(return_value=self.context))
        self.enterContext(patch.object(settings, "xhs_login_manager", manager))
        app = FastAPI()
        app.include_router(settings.router, prefix="/api")
        self.http = self.enterContext(TestClient(app))

    def test_import_and_validate(self):
        response = self.http.post("/api/settings/xhs/import-cookie", json={"raw": f"curl -b '{COOKIE}'"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        self.assertTrue(response.json()["valid"])
        self.assertEqual(response.json()["data"]["xhs_cookie"], MASKED["xhs_cookie"])
        self.assertNotIn(COOKIE, response.text)
        self.assertEqual(json.loads(self.runtime.read_text(encoding="utf-8")), {"xhs_cookie": COOKIE})
        self.search.assert_called_once_with(keyword="旅游攻略", page_size=1)
        self.reset.assert_called_once()
        self.clear.assert_called_once()

    def test_import_expired_is_saved_but_invalid(self):
        self.search.side_effect = xhs.XHSCookieExpiredError("已过期")
        response = self.http.post("/api/settings/xhs/import-cookie", json={"raw": COOKIE})
        self.assertTrue(response.json()["success"])
        self.assertFalse(response.json()["valid"])
        self.assertEqual(response.json()["reason"], "expired")
        self.assertEqual(config.settings.xhs_cookie, COOKIE)

    def test_import_incomplete_does_not_save(self):
        for raw in ("a1=only", "", "  ", "curl -b 'a1=device; web_session='"):
            response = self.http.post("/api/settings/xhs/import-cookie", json={"raw": raw})
            self.assertEqual(response.status_code, 422)
            self.assertIn("需包含 a1 和 web_session", response.json()["detail"])
        self.assertFalse(self.runtime.exists())
        self.client_factory.assert_not_called()

    def test_login_mode_conflict_preserves_original_session(self):
        base = "/api/settings/xhs/login/"
        started = self.http.post(base + "start?switch_account=true").json()
        self.assertEqual(self.http.post(base + "start").status_code, 409)
        self.assertEqual(self.http.post(base + "retry?session_id=other").status_code, 409)
        self.assertEqual(self.http.get(base + "status").json()["session_id"], started["session_id"])
        self.assertEqual(self.http.post(base + "cancel").json()["status"], "cancelled")
        self.assertFalse(self.runtime.exists())

    def test_login_routes(self):
        base = "/api/settings/xhs/login/"
        self.assertEqual(self.http.get(base + "status").json()["status"], "idle")
        started = self.http.post(base + "start").json()
        self.assertEqual(started["status"], "launching")
        self.assertEqual(self.http.get(base + "status").json()["session_id"], started["session_id"])
        self.assertEqual(self.http.post(base + "cancel").json()["status"], "cancelled")
        self.context.close.assert_awaited_once()
        self.assertFalse(self.runtime.exists())
