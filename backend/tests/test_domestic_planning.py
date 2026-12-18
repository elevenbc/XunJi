"""国内 P0 回归测试：全程使用固定数据，不调用地图或付费模型。"""
import asyncio
import shutil
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from app.models.schemas import Attraction, Budget, DayPlan, TripPlan, TripPlanResponse
from app.services.day_replanner import merge_replanned_day
from app.services.domestic_trip_service import DomesticMapClient, check_day, match_poi, recalculate_budget
from app.services.opening_hours import opening_warning, opening_windows
from app.services.task_manager import TripTaskManager
from app.storage.trip_repository import TripRepository


@contextmanager
def temporary_storage():
    # Inherit the temp folder's ACL. Python 3.13's Windows mode 0700 can exclude the test runner.
    directory = Path(tempfile.gettempdir()) / f"tripstar-{uuid.uuid4().hex}"
    directory.mkdir()
    try:
        yield directory
    finally:
        shutil.rmtree(directory)


def attraction(name="故宫博物院", **kwargs):
    return Attraction(name=name, address="北京市东城区", location={"longitude": 116.397, "latitude": 39.918},
        description="示例", visit_duration=kwargs.pop("visit_duration", 120), **kwargs)


def day(**kwargs):
    return DayPlan(date="2026-10-19", day_index=0, city="北京", description="原始行程",
        transportation="步行", accommodation="经济型", attractions=kwargs.pop("attractions", [attraction()]), **kwargs)


def plan():
    second = day(attractions=[attraction("天坛公园")])
    second.day_index, second.date = 1, "2026-10-20"
    return TripPlan(city="北京", start_date="2026-10-19", end_date="2026-10-20",
        days=[day(), second], weather_info=[], overall_suggestions="测试", budget=Budget(
            total_transportation=50, total_inter_city_transport=200))


class OpeningHoursTests(unittest.TestCase):
    def test_closed_day_and_regular_period(self):
        text = "周二至周日 09:00-17:00；周一闭馆"
        self.assertEqual(opening_windows(text, "", date(2026, 10, 19), None), [])
        self.assertEqual(opening_windows(text, "", date(2026, 10, 20), None), [(540, 1020)])

    def test_unknown_is_never_assumed_open_or_closed(self):
        for text in ("", "夏季09:00-18:00，冬季09:00-17:00", "周一至周五09:00-17:00（法定节假日除外）", "09:00-17:00，16:00停止入场", "09:99-17:00"):
            with self.subTest(text=text):
                self.assertIsNone(opening_windows(text, "", date(2026, 10, 19), None))

    def test_today_hours_do_not_apply_to_future_travel(self):
        self.assertEqual(opening_windows("09:00-17:00", "闭馆", date(2026, 10, 20), date(2026, 10, 19)), [(540, 1020)])
        self.assertEqual(opening_windows("09:00-17:00", "闭馆", date(2026, 10, 19), date(2026, 10, 19)), [])

    def test_split_hours_and_insufficient_time(self):
        windows = opening_windows("09:00-12:00 14:00-17:00", "", date(2026, 10, 19), None)
        self.assertEqual(opening_warning(windows, 13 * 60, 14 * 60)[0], "outside_hours")
        self.assertEqual(opening_warning(windows, 16 * 60, 18 * 60)[0], "insufficient_visit_time")
        self.assertEqual(opening_warning(windows, 14 * 60, 17 * 60)[0], "")

    def test_overnight_and_24_hours(self):
        windows = opening_windows("周一至周日 22:00-02:00", "", date(2026, 10, 20), None)
        self.assertIn((0, 120), windows)
        self.assertEqual(opening_warning(windows, 60, 90)[0], "")
        self.assertEqual(opening_windows("24小时", "", date(2026, 10, 20), None), [(0, 1440)])

    def test_missing_weekday_is_unknown(self):
        self.assertIsNone(opening_windows("周二至周日 09:00-17:00", "", date(2026, 10, 19), None))


class FakeMaps:
    def __init__(self, duration=20, hours="09:00-17:00"):
        self.duration, self.hours = duration, hours

    async def lookup(self, attraction, city):
        return {"id": "B000001", "name": attraction.name, "location": "116.397,39.918",
            "business": {"opentime_week": self.hours}}

    async def travel(self, *args):
        return self.duration


class FeasibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_check_fills_only_missing_hotel_coordinates_on_copy(self):
        original = day(hotel={"name": "旅行酒店"})
        async with DomesticMapClient(api_key="") as maps:
            with patch.object(maps, "lookup", return_value=None), patch.object(maps, "_get", return_value={
                "pois": [{"location": []}, {"location": "0,0"}, {"location": "116.41,39.91"}]
            }) as get:
                checked = await check_day(original, "北京", maps)
                self.assertIsNone(original.hotel.location)
                self.assertEqual(checked.hotel.location.model_dump(), {"longitude": 116.41, "latitude": 39.91})
                await check_day(checked, "北京", maps)
                get.assert_awaited_once_with("v5/place/text", {
                    "keywords": "旅行酒店", "region": "北京", "city_limit": "true", "page_size": 3,
                })

    async def test_hotel_lookup_failure_preserves_location_and_schedule(self):
        async with DomesticMapClient(api_key="") as maps:
            with patch.object(maps, "lookup", return_value=None), patch.object(maps, "_get", side_effect=TimeoutError) as get:
                for location in (None, {"longitude": 0, "latitude": 0}):
                    original = day(hotel={"name": "旅行酒店", "location": location})
                    checked = await check_day(original, "北京", maps)
                    self.assertEqual(checked.hotel, original.hotel)
                    self.assertEqual(checked.attractions[0].estimated_arrival, original.start_time)
                self.assertEqual(get.await_count, 2)

    async def test_photo_is_optional_without_cookie_or_on_search_failure(self):
        from app.api.routes import poi
        app = FastAPI()
        app.include_router(poi.router, prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            with patch("app.config.get_settings") as settings, \
                    patch("app.services.xhs_service.get_photo_from_xhs", side_effect=RuntimeError) as search:
                for cookie in ("", "expired"):
                    settings.return_value.xhs_cookie = cookie
                    response = await client.get("/api/poi/photo", params={"name": "故宫", "city": "北京"})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), {"success": True, "data": {"name": "故宫", "photo_url": ""}})
                search.assert_awaited_once()

    async def test_check_only_adds_advice_preserves_order_and_content(self):
        original = day(attractions=[attraction(locked=True), attraction("景山公园")])
        result = await check_day(original, "北京", FakeMaps())
        self.assertEqual([a.name for a in result.attractions], [a.name for a in original.attractions])
        self.assertEqual(result.attractions[0].description, original.attractions[0].description)
        self.assertTrue(result.attractions[0].locked)
        self.assertEqual(result.attractions[1].estimated_arrival, "11:20")
        self.assertIsNone(original.attractions[0].estimated_arrival)
        self.assertFalse(result.schedule_stale)

    async def test_unknown_route_does_not_create_fake_arrival_time(self):
        original = day(attractions=[attraction(), attraction("景山公园"), attraction("北海公园")])
        result = await check_day(original, "北京", FakeMaps(duration=None))
        self.assertIsNone(result.attractions[1].estimated_arrival)
        self.assertIsNone(result.attractions[2].estimated_arrival)
        self.assertIn("travel_unknown", [w.code for w in result.warnings])

    async def test_unknown_hours_are_advice_not_failure(self):
        result = await check_day(day(), "北京", FakeMaps(hours=""))
        self.assertIn("hours_unknown", [w.code for w in result.warnings])
        self.assertEqual(len(result.attractions), 1)

    def test_poi_must_match_both_name_and_location(self):
        pois = [{"name": "故宫博物院", "location": "121.0,31.0"},
            {"name": "故宫博物院停车场", "location": "116.397,39.918"},
            {"name": "故宫博物院", "location": "116.397,39.918", "cityname": "北京市", "id": "correct"}]
        self.assertEqual(match_poi(attraction(), pois, "北京")["id"], "correct")
        self.assertIsNone(match_poi(attraction(), [pois[0]], "北京"))
        self.assertIsNone(match_poi(attraction(), [pois[2]], "上海"))

    def test_budget_preserves_intercity_and_decimal_prices(self):
        result = plan()
        result.days[0].attractions[0].ticket_price = 35.5
        recalculate_budget(result)
        self.assertEqual(result.budget.total_inter_city_transport, 200)
        self.assertEqual(result.budget.total, 285.5)


class ReplanningTests(unittest.TestCase):
    def test_locked_slot_and_other_day_fields_are_preserved(self):
        original = day(attractions=[attraction("景山公园"), attraction(locked=True)])
        generated = day(attractions=[attraction("北海公园"), attraction("故宫博物院", ticket_price=999)])
        generated.date, generated.city = "2099-01-01", "错误城市"
        result = merge_replanned_day(original, generated, {})
        self.assertEqual(result.attractions[1].model_dump(), original.attractions[1].model_dump())
        self.assertEqual(result.attractions[0].name, "北海公园")
        self.assertEqual((result.city, result.date), (original.city, original.date))
        self.assertEqual(original.attractions[0].name, "景山公园")

    def test_model_sources_are_discarded(self):
        generated = day(attractions=[attraction("北海公园", sources=[{
            "kind": "xhs", "title": "模型编造", "url": "https://example.com", "fetched_at": "2026-10-19"}])])
        self.assertEqual(merge_replanned_day(day(), generated, {}).attractions[0].sources, [])


class ReplanningWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_selected_day_changes_and_coordinates_come_from_collector(self):
        from app.services.day_replanner import replan_day
        original = plan()
        other_day = original.days[1].model_dump()
        generated = day(attractions=[attraction("北海公园")])
        generated.attractions[0].location.longitude = 0  # 不信任模型坐标
        def collect(city, keywords, language, evidence):
            evidence["北海公园"] = {"name_zh": "北海公园", "location": {"longitude": 116.389, "latitude": 39.925}, "sources": []}
            return "真实候选"
        class FakeLLM:
            def invoke(self, *args, **kwargs):
                return generated.model_dump_json()
        async def checked(result, day_index):
            return result
        with patch("app.services.xhs_service.search_xhs_attractions", side_effect=collect), \
             patch("app.services.llm_service.get_llm", return_value=FakeLLM()), \
             patch("app.services.day_replanner.check_plan", side_effect=checked):
            result = await replan_day(original, 0, "换一个景点")
        self.assertEqual(result.days[1].model_dump(), other_day)
        self.assertEqual(result.days[0].attractions[0].location.longitude, 116.389)
        self.assertEqual(original.days[0].attractions[0].name, "故宫博物院")


class PersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app.api.routes import trip
        temp_dir = self.enterContext(temporary_storage())
        self.repo = TripRepository(temp_dir / "app.db")
        self.manager = TripTaskManager(self.repo)
        self.enterContext(patch.object(trip, "task_manager", self.manager))
        self.enterContext(patch.object(trip, "DomesticMapClient"))
        self.original = plan()
        self.manager.create_task("1234abcd")
        self.manager.update_task("1234abcd", status="completed", strict=True,
            result=TripPlanResponse(success=True, plan_id="1234abcd", data=self.original))

        async def checked(day, city, maps):
            result = day.model_copy(deep=True)
            result.schedule_stale = False
            return result
        self.enterContext(patch.object(trip, "check_day", side_effect=checked))
        app = FastAPI()
        app.include_router(trip.router, prefix="/api")
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        )

    async def test_save_survives_reload_and_rejects_stale_revision(self):
        draft = self.original.model_copy(deep=True)
        draft.days[0].attractions[0].ticket_price = 12.5
        response = await self.client.put("/api/trip/plans/1234abcd", json={"plan": draft.model_dump(), "expected_revision": 1})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["revision"], 2)
        self.assertEqual(response.json()["data"]["days"][1], self.original.days[1].model_dump(mode="json"))
        self.manager._tasks.clear()
        stored = self.manager.get_task("1234abcd")["result"]
        self.assertEqual(stored["data"]["days"][0]["attractions"][0]["ticket_price"], 12.5)
        conflict = await self.client.put("/api/trip/plans/1234abcd", json={"plan": draft.model_dump(), "expected_revision": 1})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(self.manager.get_task("1234abcd")["result"]["revision"], 2)

    async def test_invalid_date_change_does_not_overwrite_original(self):
        draft = self.original.model_copy(deep=True)
        draft.days[0].date = "2026-10-22"
        response = await self.client.put("/api/trip/plans/1234abcd", json={"plan": draft.model_dump(), "expected_revision": 1})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.manager.get_task("1234abcd")["result"]["data"], self.original.model_dump(mode="json"))

    async def test_disk_failure_preserves_original(self):
        with patch.object(self.repo, "upsert_task", side_effect=OSError("disk full")):
            response = await self.client.put("/api/trip/plans/1234abcd", json={"plan": self.original.model_dump(), "expected_revision": 1})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.manager.get_task("1234abcd")["result"]["revision"], 1)

    async def test_preview_is_not_listed_in_history(self):
        self.manager.create_task("5678abcd", plan_id="1234abcd", is_preview=True)
        self.manager.update_task("5678abcd", status="completed", strict=True,
                                 result={"data": self.original.model_dump()})
        response = await self.client.get("/api/trip/history")
        self.assertEqual([item["task_id"] for item in response.json()["items"]], ["1234abcd"])
        self.assertEqual(len(self.manager.list_revisions("1234abcd")), 1)

    async def test_replan_preview_does_not_overwrite_saved_plan(self):
        changed = self.original.model_copy(deep=True)
        changed.days[0].attractions = [attraction("北海公园")]
        with patch("app.services.day_replanner.replan_day", new=AsyncMock(return_value=changed)):
            response = await self.client.post("/api/trip/plans/1234abcd/replan-day", json={
                "plan": self.original.model_dump(), "expected_revision": 1, "day_index": 0})
            self.assertEqual(response.status_code, 200, response.text)
            await asyncio.sleep(0)
        status = await self.client.get(f"/api/trip/status/{response.json()['task_id']}")
        self.assertEqual(status.json()["status"], "completed")
        self.assertEqual(status.json()["result"]["data"]["days"][0]["attractions"][0]["name"], "北海公园")
        self.assertEqual(self.manager.get_task("1234abcd")["result"]["data"]["days"][0]["attractions"][0]["name"], "故宫博物院")


if __name__ == "__main__":
    unittest.main()
