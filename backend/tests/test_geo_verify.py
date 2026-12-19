"""Offline regressions for 382d48ce. No network, credentials or local data required."""
import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

import httpx
from fastapi import FastAPI

from app.api.routes import poi
from app.models.schemas import Attraction, DayPlan, Location, POIInfo, SourceReference, TripPlan
from app.planner.geo_verify import verify_and_relocate_plan_locations, verify_day_locations
from app.planner.route_optimizer import optimize_plan_routes
from app.services.amap_service import AmapService
from app.services.domestic_trip_service import check_day, recalculate_budget
from app.services.knowledge_ingestion import extract_knowledge_from_notes


def loc(x, y):
    return Location(longitude=x, latitude=y)


def stop(name, x, y, key=""):
    return Attraction(name=name, description="", address="误匹配", visit_duration=45, location=loc(x, y), poi_id=key,
                      sources=[SourceReference(kind="xhs", title="冬游", url="https://xhslink.com/a", fetched_at="")])


def day(zone, *stops):
    return DayPlan(city="新疆", date="2026-12-07", day_index=6, zone=zone, description="冬季自驾",
                   transportation="自驾", accommodation="", attractions=list(stops))


def plan(*days):
    return TripPlan(city="新疆", scope="province", start_date="2026-12-01", end_date="2026-12-10",
                    days=list(days), overall_suggestions="")


def hit(name, x, y):
    return POIInfo(id="id-" + name, name=name, type="风景名胜", address="新地址", location=loc(x, y))


class GeoTests(unittest.IsolatedAsyncioTestCase):
    async def test_xinjiang_cluster_and_geocoded_zone(self):
        kanas = day("喀纳斯", stop("神仙湾", 77.8476, 35.5676, "wrong"),
                    stop("月亮湾", 81.3222, 43.9351), stop("喀纳斯湖", 87.1, 48.7, "lake"),
                    stop("卧龙湾", 87.13, 48.65, "bay"))
        lake = day("赛里木湖", stop("松树头", 87.5587, 43.3661))
        lake.day_index, lake.date = 2, "2026-12-03"
        matches = {"喀纳斯 神仙湾": hit("神仙湾", 87.12, 48.69), "喀纳斯 月亮湾": hit("月亮湾", 87.11, 48.68),
                   "赛里木湖 松树头": hit("松树头", 81.15, 44.57)}

        async def search(term, **kwargs):
            self.assertEqual(kwargs, dict(city="新疆", citylimit=True, limit=5))
            match = matches[term]
            return [hit(match.name, 0, 0), hit(match.name + "停车场", 87.1, 48.7),
                    hit(match.name, 77.8, 35.5), match]

        maps = SimpleNamespace(ageocode=AsyncMock(return_value=loc(81.18, 44.6)), asearch_poi=AsyncMock(side_effect=search))
        await verify_and_relocate_plan_locations(plan(lake, kanas), maps)
        maps.ageocode.assert_awaited_once_with("赛里木湖", "新疆")
        for a, match in zip([*kanas.attractions[:2], lake.attractions[0]], matches.values()):
            self.assertEqual((a.location, a.poi_id, a.address), (match.location, match.id, match.address))
            self.assertEqual([s.kind for s in a.sources], ["xhs", "amap"])
        self.assertFalse(kanas.warnings or lake.warnings)

    async def test_outlier_retained_on_reorder_and_recheck_then_resolved(self):
        d = day("喀纳斯", stop("喀纳斯湖", 87.1, 48.7, "a"), stop("月亮湾", 81.3222, 43.9351),
                stop("观鱼台", 87.3, 48.7, "b"), stop("卧龙湾", 87.11, 48.7, "c"))
        maps = SimpleNamespace(asearch_poi=AsyncMock(return_value=[]), lookup=AsyncMock(return_value=None))
        await verify_day_locations(d, maps)
        optimized, _ = optimize_plan_routes(plan(d))
        checked = await check_day(optimized.days[0], "新疆", maps)
        warning, = [w for w in checked.warnings if w.code == "location_outlier"]
        self.assertEqual((warning.severity, warning.attraction_index), ("warning", 1))
        self.assertIn("月亮湾", warning.message)
        self.assertIn("编辑/纠偏", warning.message)
        self.assertEqual(checked.attractions[1].location, loc(81.3222, 43.9351))
        maps.asearch_poi.side_effect = [[], [], [hit("月亮湾", 87.12, 48.7)]]
        checked = await check_day(checked, "新疆", maps)
        self.assertFalse(any(w.code == "location_outlier" for w in checked.warnings))
        maps.asearch_poi.assert_awaited_with("喀纳斯 月亮湾", city="新疆", citylimit=False, limit=5)

    async def test_check_rejects_remote_hours_and_preserves_warning_without_anchor(self):
        d = day("喀纳斯", stop("神仙湾", 87.12, 48.69))
        maps = SimpleNamespace(ageocode=AsyncMock(return_value=loc(87.1, 48.7)), lookup=AsyncMock(return_value={
            "name": "神仙湾", "location": "77.8476,35.5676", "id": "wrong", "business": {"opentime_week": "09:00-17:00"},
        }))
        checked = await check_day(d, "新疆", maps)
        self.assertFalse(checked.attractions[0].poi_id)
        self.assertEqual(checked.attractions[0].opening_hours.status, "unknown")
        d.attractions[0].location = loc(77.8476, 35.5676)
        await verify_day_locations(d, maps)
        maps.ageocode.return_value = None
        checked = await check_day(d, "新疆", maps)
        self.assertEqual([w for w in checked.warnings if w.code == "location_outlier"], d.warnings)
        self.assertEqual(len(d.warnings), 1)

    async def test_tied_ids_use_zone_and_only_verified_corridor_is_exempt(self):
        d = day("起点", stop("起点公园", 81, 44, "a"), stop("途中公园", 84, 44, "b"),
                stop("异地公园", 88, 49, "c"))
        d.day_type, d.start_anchor, d.end_anchor = "mixed", "起点", "终点"
        maps = SimpleNamespace(ageocode=AsyncMock(side_effect=lambda name, city: loc(87 if name == "终点" else 81, 44)),
                               asearch_poi=AsyncMock(return_value=[]))
        await verify_day_locations(d, maps, route_mode="regional_loop")
        self.assertEqual([w.attraction_index for w in d.warnings], [2])

    async def test_city_vs_regional_threshold(self):
        d = day("城区", stop("公园", 81, 44, "a"), stop("郊区", 82.2, 44))
        await verify_day_locations(d, None, route_mode="urban")
        self.assertEqual(d.warnings[0].code, "location_outlier")
        await verify_day_locations(d, None, route_mode="regional_loop")
        self.assertFalse(d.warnings)
        d.accommodation_cost = 260.5
        trip = plan(d)
        recalculate_budget(trip)
        self.assertEqual(trip.budget.total, 260.5)

    def test_ingestion_qualifies_only_once(self):
        geo = Mock(return_value=None)
        llm = SimpleNamespace(invoke=Mock(return_value='{"pois":[{"name":"神仙湾","zone":"喀纳斯"},'
                                                      '{"name":"喀纳斯湖","zone":"喀纳斯"}]}'))
        extract_knowledge_from_notes("新疆", [{"note_id": "x", "text": "神仙湾 喀纳斯湖", "fetched_at": ""}],
                                     geocoder=geo, llm=llm)
        geo.assert_has_calls([call("喀纳斯 神仙湾", "新疆"), call("喀纳斯湖", "新疆")], any_order=True)


class AmapProtectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_and_stop_after_two(self):
        service = AmapService("test", min_interval=0)
        for success in (True, False):
            responses = [httpx.Response(200, json={"status": "0", "infocode": "10021"}) for _ in range(3)]
            if success:
                responses[-1] = httpx.Response(200, json={"status": "1", "geocodes": [{"location": "87,48"}]})
            with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", side_effect=responses) as send, \
                    patch("asyncio.sleep", new_callable=AsyncMock) as sleep:
                self.assertEqual(await service.ageocode("喀纳斯"), loc(87, 48) if success else None)
                self.assertEqual(send.await_count, 3)
                self.assertEqual(sleep.await_args_list, [call(.45), call(.9)])

    async def test_shared_interval_across_concurrent_calls(self):
        times = []

        async def send(req):
            times.append(asyncio.get_running_loop().time())
            return httpx.Response(200, json={"status": "1"})

        with patch.dict(os.environ, AMAP_MIN_INTERVAL_SEC="0.02"), \
                patch.object(httpx.AsyncHTTPTransport, "handle_async_request", side_effect=send):
            await asyncio.gather(*(AmapService("test-shared").asearch_poi("酒店", "新疆") for _ in range(4)))
        self.assertEqual(len(times), 4)
        self.assertGreaterEqual(times[-1] - times[0], .055)

    async def test_search_contract(self):
        app = FastAPI()
        app.include_router(poi.router, prefix="/api")
        search = AsyncMock(return_value=[hit("神仙湾", 87, 48)])
        with patch.object(poi, "get_amap_service", return_value=SimpleNamespace(asearch_poi=search)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                url = "/api/poi/search?keywords=神仙湾"
                self.assertEqual((await client.get(url)).json()["data"][0]["name"], "神仙湾")
                search.assert_awaited_with("神仙湾", city="", citylimit=False, limit=8)
                await client.get(url + "&city=新疆&citylimit=true&limit=20")
                search.assert_awaited_with("神仙湾", city="新疆", citylimit=True, limit=20)
                for limit in (0, 21):
                    self.assertEqual((await client.get(url + f"&limit={limit}")).status_code, 422)
                self.assertEqual(search.await_count, 2)
