import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from app.models.schemas import Hotel, Location
from app.planner.supervisor import Supervisor
from app.services.domestic_trip_service import DomesticMapClient, check_day
from app.services.endpoints import map_candidates, select_endpoint
from app.services.hours_cache import HoursCache
from app.services.opening_hours import visit_schedule
from test_domestic_planning import FakeMaps, day, temporary_storage, attraction
from test_supervisor import Maps, review, pair


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_area_stay_and_hotel_conflict(self):
        hotel = Hotel(name="吐鲁番花茶旅馆", poi_id="ABCDEF",
                      location=Location(longitude=89.1, latitude=42.9))
        ep, query = select_endpoint("吐鲁番市高昌区酒店", "吐鲁番市", hotel, "吐鲁番市·高昌区")
        self.assertEqual((ep.poi_id, ep.status, query), ("ABCDEF", "verified", ""))
        conflict, _ = select_endpoint("另一家酒店", "吐鲁番市", hotel, "吐鲁番市·高昌区")
        self.assertEqual(conflict.status, "conflict")
        self.assertIsNone(conflict.location)

    async def test_hub_choices(self):
        maps = FakeMaps()
        maps.transport_poi = AsyncMock(return_value=("", None, ["上海虹桥站", "上海虹桥机场"]))
        got = await check_day(day(start_anchor="上海虹桥枢纽（取车后进入市区）",
                                  end_anchor="返程交通枢纽（机场/火车站）"), "上海", maps, verify_geo=False)
        maps.transport_poi.assert_awaited_once_with("上海虹桥枢纽", "上海")
        self.assertEqual(len(got.timeline.origin.candidates), 2)
        self.assertIsNone(got.timeline.travel_minutes)
        row = dict(name="北京站", location="116.4,39.9", id="b1", cityname="北京市")
        self.assertEqual(map_candidates([row], "北京站", "北京")[0], "b1")
        self.assertIsNone(map_candidates([row, dict(row, id="b2")], "北京站", "北京")[1])

    async def test_same_place_needs_map_identity(self):
        maps = FakeMaps()
        maps.travel = AsyncMock(return_value=10)
        maps.anchor = AsyncMock(return_value=None)
        maps.exact_place = AsyncMock(side_effect=["B000001", "other"])
        for expected in (0, None):
            got = await check_day(day(end_anchor="故宫博物院"), "北京", maps, verify_geo=False)
            self.assertEqual(got.timeline.outbound_minutes, expected)
            self.assertEqual(got.timeline.travel_minutes, expected)
            self.assertEqual(any(w.code == "destination_unknown" for w in got.warnings), expected is None)
        maps.travel.assert_not_awaited()

    async def test_invalid_local_duration(self):
        maps = FakeMaps(duration=890)
        maps.anchor = AsyncMock(return_value=Location(longitude=116.4, latitude=39.9))
        result = await check_day(day(end_anchor="北京南站"), "北京", maps, verify_geo=False)
        self.assertIsNone(result.timeline.travel_minutes)
        self.assertEqual(result.timeline.destination.travel_status, "pending")
        self.assertIn("duration_outlier_unknown", {w.code for w in result.warnings})

    async def test_regional_named_airport_and_duplicated_place(self):
        def record(name, city, point, key):
            return dict(name=name, cityname=city, location=point, id=key)

        async with DomesticMapClient(api_key="") as maps:
            maps.route_mode = "regional_loop"
            airport = "西双版纳嘎洒国际机场"
            points = [record("外滩", "上海市", "121.49,31.23", "a"),
                      record("外滩", "上海市", "121.4902,31.23", "b")]
            maps._get = AsyncMock(side_effect=[
                {"pois": [record("普洱思茅机场", "普洱市", "100.95,22.79", "local")]},
                {"pois": [record(airport, "西双版纳傣族自治州", "100.77,21.97", "named")]},
                {"pois": points}, {"pois": points}])
            self.assertEqual((await maps.transport_poi(airport, "普洱市"))[0], "named")
            self.assertIsNone(await maps.exact_place("外滩", "上海"))
            self.assertEqual(await maps.exact_place("外滩", "上海", "121.49,31.23"), "a")

    async def test_city_center_and_similar_bus_stop_are_not_verified_endpoints(self):
        async with DomesticMapClient(api_key="") as maps:
            maps.anchors["西双版纳", "景洪市"] = Location(longitude=100.8, latitude=22.0)
            maps._get = AsyncMock(side_effect=[
                {"geocodes": [dict(level="市", formatted_address="西双版纳傣族自治州", location="100.8,22")]},
                {"geocodes": [dict(level="公交地铁站点", formatted_address="告庄西双景(公交站)", location="100.8,22")]}])
            self.assertIsNone(await maps.anchor("西双版纳", "景洪市"))
            self.assertIsNone(await maps.anchor("告庄西双景·星光夜市", "景洪市"))

    def test_season_and_last_admission(self):
        text = "10月8日至次年3月31日 周一至周日 10:00-19:30 最晚进入18:00；4月1日至10月7日 08:00-21:00"
        self.assertEqual(visit_schedule(text, "", date(2026, 12, 23), None), ([(600, 1170)], 1080))
        self.assertEqual(visit_schedule(text, "", date(2026, 4, 1), None), ([(480, 1260)], None))
        for uncertain in ["周一09:00-17:00 法定节假日除外", "夏季09:00-17:00", "09:00-17:00 最晚进入18:00",
                          "1月至6月 10:00-11:00；5月至7月 09:00-11:00"]:
            self.assertEqual(visit_schedule(uncertain, "", date(2026, 5, 4), None), (None, None))

    async def test_local_swap_preserves_visit_duration_and_first_time(self):
        draft = pair()
        draft.days[0].attractions.append(attraction("北海公园"))
        result = await Supervisor().run(review(draft), Maps({"北海公园": "08:00-18:00 最晚进入10:00"}))
        self.assertEqual(result.days[0].attractions[0].name, "北海公园")
        self.assertEqual(result.days[0].start_time, "09:00")
        self.assertEqual(result.days[0].attractions[0].visit_duration, 120)
        self.assertEqual(result.days[0].timeline.status, "PASS")

    async def test_first_gate_wait_preserves_arrival_and_full_visit(self):
        state = review(pair())
        state.plan.days[0].attractions[1].locked = True
        result = await Supervisor().run(state, Maps({"故宫博物院": "10:00-18:00"}))
        first = result.days[0].attractions[0]
        self.assertEqual((first.estimated_arrival, first.estimated_departure), ("09:00", "12:00"))
        self.assertEqual(result.days[0].wait_before, {0: 60})
        self.assertEqual(result.days[0].timeline.break_minutes, 60)

    def test_hub_in_county_level_city_and_non_transport_poi(self):
        airport = dict(id="A1", name="西双版纳嘎洒国际机场", cityname="西双版纳傣族自治州",
                       adname="景洪市", typecode="150104", location="100.77,21.97")
        self.assertEqual(map_candidates([airport], airport["name"], "景洪市")[0], "A1")
        self.assertIsNone(map_candidates([dict(airport, typecode="170200")], airport["name"], "景洪市")[1])

    def test_month_override_and_weekday_groups(self):
        hours = "全年9:00-18:00,暑期7月1日-8月31日:9:00-21:00"
        self.assertEqual(visit_schedule(hours, "", date(2026, 7, 1), None)[0], [(540, 1260)])
        self.assertEqual(visit_schedule(hours, "", date(2026, 12, 1), None)[0], [(540, 1080)])
        hours = "周二至周五,周日 09:00-17:00；周六 09:00-19:00"
        self.assertEqual(visit_schedule(hours, "", date(2026, 12, 23), None)[0], [(540, 1020)])

    def test_cache_expiry_and_original_date(self):
        with temporary_storage() as folder:
            cache = HoursCache(folder / "hours.db")
            with patch("app.services.hours_cache.time.time", return_value=100000):
                cache.put(dict(id="A", name="公园", business={"opentime_week": "09:00-17:00"}))
                self.assertTrue(cache.get("A")["_hours_fetched"])
                self.assertIsNone(cache.get("B"))
            self.assertIsNone(cache.get("A"))
