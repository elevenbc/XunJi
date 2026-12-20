import unittest
from unittest.mock import AsyncMock

from app.models.schemas import Hotel, Location, Meal, TimingPolicy
from app.services.domestic_trip_service import check_day, check_days
from test_domestic_planning import FakeMaps, plan, day, attraction


def hotel():
    return Hotel(name="前门酒店", location=Location(longitude=116.41, latitude=39.90))


class TimelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_round_trip_and_breaks_not_double_counted(self):
        item = day(attractions=[attraction(visit_duration=180), attraction("景山公园")],
                   meals=[Meal(type="lunch", name="午饭")], hotel=hotel(), transfer_info="高德估算约300分钟")
        item.transportation = "自驾"
        maps = FakeMaps(hours="24小时")
        maps.travel = AsyncMock(side_effect=[180, 30, 20])
        checked = await check_day(item, "北京", maps, previous=day(hotel=hotel()))
        info = checked.timeline
        self.assertEqual(info.suggested_departure, "05:45")
        self.assertEqual(info.estimated_finish, "15:35")
        self.assertEqual(info.total_minutes, 590)
        self.assertEqual(info.break_minutes, 60)
        self.assertEqual(info.travel_minutes, 230)
        self.assertEqual(info.status, "PASS")
        self.assertEqual(checked.attractions[0].estimated_arrival, "09:00")
        self.assertEqual(checked.attractions[1].estimated_arrival, "13:05")
        self.assertIsNone(item.timeline)

    async def test_unknown_leg_is_not_free(self):
        checked = await check_day(day(hotel=hotel()), "北京", FakeMaps(duration=None))
        self.assertIsNone(checked.timeline.total_minutes)
        self.assertIsNone(checked.timeline.estimated_finish)
        self.assertEqual(checked.timeline.status, "WARN_UNVERIFIED")
        self.assertEqual(checked.attractions[0].estimated_arrival, "09:00")

    async def test_transfer_only_and_driving_cap(self):
        item = day(attractions=[], hotel=hotel(), is_transfer_day=True, timing=TimingPolicy(max_driving_minutes=240))
        item.transportation = "自驾"
        maps = FakeMaps()
        maps.travel = AsyncMock(return_value=300)
        checked = await check_day(item, "北京", maps, previous=day(hotel=hotel()))
        self.assertEqual(checked.timeline.total_minutes, 315)
        self.assertEqual(checked.timeline.status, "FAIL_HARD")
        self.assertIn("driving_limit", [w.code for w in checked.warnings])
        maps.travel.assert_awaited_once()

    async def test_hub_overrides_previous_hotel(self):
        maps = FakeMaps()
        maps.anchor = AsyncMock(return_value=Location(longitude=116.4, latitude=39.9))
        maps.travel = AsyncMock(return_value=30)
        await check_day(day(start_anchor="北京站"), "北京", maps, previous=day(hotel=hotel()))
        self.assertEqual(maps.travel.await_args.args[0], "116.4,39.9")

    async def test_day_check_uses_prior_hotel_without_changing_prior_day(self):
        draft = plan()
        draft.days[0].hotel = hotel()
        checked = await check_days(draft, [1], FakeMaps())
        self.assertEqual(checked.days[0], draft.days[0])
        self.assertEqual(checked.days[1].timeline.suggested_departure, "08:40")
        self.assertEqual(checked.days[1].timeline.status, "PASS")

    async def test_unknown_hours_and_closure_are_distinct(self):
        for hours, status in (("", "WARN_UNVERIFIED"), ("周一闭馆", "FAIL_HARD"), ("09:00-17:00", "PASS"),
                              ("周一闭馆；周一 08:00-18:00", "WARN_UNVERIFIED")):
            with self.subTest(hours=hours):
                checked = await check_day(day(), "北京", FakeMaps(hours=hours))
                self.assertEqual(checked.timeline.status, status)
