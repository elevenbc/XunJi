import unittest
from datetime import date
from unittest.mock import AsyncMock

from pydantic import ValidationError
from app.models.schemas import Location, TripAccess, TripRequest, VisitWindow
from app.planner.intent import build_rule_brief
from app.planner.supervisor import Supervisor
from app.planner.trip_access import apply_trip_access
from app.planner.visit_constraints import PERIODS
from app.services.domestic_trip_service import check_day
from app.services.endpoints import map_candidates, same_place_id
from app.services.opening_hours import visit_schedule
from test_domestic_planning import attraction, plan, FakeMaps
from test_supervisor import Maps, pair, review


def request(**kwargs):
    return TripRequest(city="北京", travel_days=2, start_date="2026-10-19", end_date="2026-10-20",
                       transportation="自驾", accommodation="经济型酒店", **kwargs)


def apply(draft, **kwargs):
    req = request(**kwargs)
    apply_trip_access(draft, req, build_rule_brief(req))
    return draft


def window(label, *, explicit=False):
    start, end = PERIODS[label]
    return VisitWindow(label=label, earliest=start, latest=end, explicit=explicit)


def flexible_day(*stops):
    draft = plan()
    draft.days = draft.days[:1]
    draft.days[0].flexible_start = True
    draft.days[0].attractions = list(stops)
    return draft


class FlexTests(unittest.IsolatedAsyncioTestCase):
    def test_overnight_link_preserves_independent_destination(self):
        draft = plan()
        d, following = draft.days
        from app.models.schemas import Hotel
        d.hotel = Hotel(name="已选酒店", poi_id="HOTEL01", location=d.attractions[0].location)
        d.overnight_zone = following.start_anchor = "东城区"
        d.end_anchor = d.attractions[-1].name
        custom = draft.model_copy(deep=True)
        custom.days[0].end_anchor = "北京南站"
        apply(draft, free_text_input="必去故宫博物院")
        self.assertEqual((d.end_anchor, following.start_anchor), ("东城区", "东城区"))
        apply(custom, free_text_input="第一天晚上去北京南站")
        self.assertEqual(custom.days[0].end_anchor, "北京南站")

    def test_form_beats_notes_and_rejects_inconsistent_scope(self):
        draft = apply(plan(), access={"origin":" 北京西站 ", "destination":"北京南站"},
                      free_text_input="北京站出发")
        self.assertEqual(draft.days[0].start_anchor, "北京西站")
        self.assertEqual(draft.days[-1].end_anchor, "北京南站")
        self.assertEqual(draft.days[0].start_source, "form")
        with self.assertRaises(ValidationError):
            TripAccess(mode="visits", destination="火车站")

    async def test_generated_boundary_is_not_confirmation(self):
        draft = plan()
        draft.days[0].start_anchor = "北京南站"
        apply(draft)
        maps = FakeMaps()
        maps.transport_poi = AsyncMock(return_value=("A", None, []))
        checked = await check_day(draft.days[0], "北京", maps, verify_geo=False)
        self.assertEqual(checked.timeline.origin.reason, "unconfirmed")
        self.assertEqual(checked.timeline.origin.candidates, ["北京南站"])
        self.assertIsNone(checked.timeline.travel_minutes)

    async def test_explicit_visits_preserve_interior_connection(self):
        draft = plan()
        draft.days[0].end_anchor = "北京南站"
        apply(draft, access={"mode":"visits"})
        checked = await check_day(draft.days[0], "北京", FakeMaps(), verify_geo=False)
        self.assertEqual(checked.timeline.origin.reason, "outside_scope")
        self.assertEqual(checked.timeline.inbound_minutes, 0)
        self.assertIsNone(checked.timeline.outbound_minutes)
        self.assertEqual(draft.days[1].end_source, "visits")

    async def test_transfer_before_first_visit_not_charged_in_visits_mode(self):
        draft = plan()
        draft.days[0].attractions = []
        draft.days[0].is_transfer_day = True
        apply(draft, access={"mode":"visits"})
        checked = await check_day(draft.days[0], "北京", FakeMaps(), verify_geo=False)
        self.assertEqual(checked.timeline.travel_minutes, 0)
        self.assertEqual(draft.days[1].start_source, "visits")

    async def test_flexible_delay_keeps_duration_and_avoids_wait(self):
        draft = apply(plan())
        stop = draft.days[0].attractions[0]
        stop.reservation_required, stop.reservation_tips = True, "建议提前一天预约"
        result = await Supervisor().run(review(draft), Maps({"故宫博物院":"10:00-17:00"}))
        first = result.days[0]
        self.assertEqual(first.start_time, "10:00")
        self.assertTrue(first.attractions[0].reservation_required)
        self.assertEqual(first.attractions[0].reservation_tips, stop.reservation_tips)
        self.assertEqual(first.attractions[0].estimated_departure, "12:00")
        self.assertFalse(first.wait_before)
        self.assertEqual(draft.days[0].start_time, "09:00")

    async def test_fixed_times_preserved(self):
        for opts in ({"first_arrival":"09:00"}, {"free_text_input":"上午九点抵达"}, {"flexible_start":False}):
            draft = apply(plan(), **opts)
            result = await Supervisor().run(review(draft), Maps({"故宫博物院":"10:00-17:00"}))
            self.assertEqual(result.days[0].start_time, "09:00")
            self.assertEqual(result.days[0].wait_before, {0:60})
            self.assertIn("long_wait", {w.code for w in result.days[0].warnings})

    async def test_two_reservation_reminders_allow_verified_swap(self):
        draft = apply(pair())
        for s in draft.days[0].attractions:
            s.reservation_required, s.reservation_tips = True, "预约" + s.name
        result = await Supervisor().run(review(draft), Maps({"故宫博物院": "10:00-17:00"}))
        d = result.days[0]
        self.assertEqual((d.start_time, d.wait_before), ("09:00", {}))
        self.assertEqual([(s.name, s.reservation_required, s.reservation_tips, s.visit_duration)
                          for s in d.attractions], [("景山公园", True, "预约景山公园", 120),
                                                    ("故宫博物院", True, "预约故宫博物院", 120)])

    async def test_lock_or_explicit_window_blocks_shift_and_exchange_on_either_side(self):
        for slot in (0, 1):
            for field in ("locked", "visit_window"):
                with self.subTest(slot=slot, field=field):
                    draft = flexible_day(attraction(), attraction("景山公园"))
                    setattr(draft.days[0].attractions[slot], field,
                            True if field == "locked" else window("上午", explicit=True))
                    result = await Supervisor().run(review(draft), Maps({"故宫博物院": "10:00-17:00"}))
                    d = result.days[0]
                    self.assertEqual(d.start_time, "09:00")
                    self.assertEqual([s.name for s in d.attractions], ["故宫博物院", "景山公园"])

    async def test_dawn_needs_an_open_period_for_the_entire_visit(self):
        for hours, expected in [("08:00-19:00", "08:00"), ("06:00-19:00", "07:30"),
                                ("", "09:00"), ("仅节假日开放", "09:00"), ("09:00-19:00", "09:00"),
                                ("08:00-08:30,09:00-19:00", "09:00")]:
            with self.subTest(hours=hours):
                state = review(flexible_day(attraction("茶林", visit_duration=60, visit_window=window("清晨"))))
                d = (await Supervisor().run(state, Maps({"茶林": hours}))).days[0]
                self.assertEqual(d.start_time, expected)
                self.assertEqual("description_time_unknown" in {w.code for w in d.warnings}, expected == "09:00")
                self.assertEqual(d.attractions[0].visit_duration, 60)
                if not hours:
                    self.assertEqual(d.timeline.status, "WARN_UNVERIFIED")
                    self.assertIn("hours_unknown", {w.code for w in d.warnings})

    async def test_late_only_day_keeps_unknown_hours_and_unknown_inbound(self):
        for label, expected in (("下午", "12:00"), ("傍晚", "16:30"), ("夜间", "18:00")):
            draft = flexible_day(attraction("夜市", visit_window=window(label)))
            draft.days[0].start_source = "pending"
            state = review(draft)
            d = (await Supervisor().run(state, Maps({"夜市": ""}))).days[0]
            self.assertEqual((d.start_time, d.timeline.status), (expected, "WARN_UNVERIFIED"))
            self.assertIsNone(d.timeline.travel_minutes)
            codes = {w.code for w in d.warnings}
            self.assertTrue({"hours_unknown", "endpoint_unknown"} <= codes)
            self.assertNotIn("description_time_unknown", codes)
            self.assertEqual((state.attempts, state.version, state.cross_attempts), (1, 1, 0))

    async def test_opening_and_description_conflicts_share_one_adjustment(self):
        for hours, expected in (("10:00-22:00", "16:30"), ("17:30-22:00", "17:30")):
            state = review(flexible_day(attraction("夜市", visit_window=window("傍晚"))))
            d = (await Supervisor().run(state, Maps({"夜市": hours}))).days[0]
            self.assertEqual((d.start_time, d.timeline.status), (expected, "PASS"))
            self.assertEqual((state.attempts, state.version), (1, 1))

    async def test_all_afternoon_stops_shift_together(self):
        state = review(flexible_day(attraction("展馆", visit_window=window("下午")),
                                    attraction("公园", visit_window=window("下午"))))
        d = (await Supervisor().run(state, Maps())).days[0]
        self.assertEqual([s.estimated_arrival for s in d.attractions], ["12:00", "14:10"])
        self.assertEqual(d.timeline.status, "PASS")

    async def test_earlier_start_cannot_add_a_wait_exceeding_day_limit(self):
        later = VisitWindow(label="早间", earliest=570, latest=660, explicit=False)
        draft = flexible_day(attraction("茶林", visit_duration=60, visit_window=window("清晨")),
                             attraction("古寨", visit_duration=60, visit_window=later))
        draft.days[0].timing.max_day_minutes = 140
        state = review(draft)
        d = (await Supervisor().run(state, Maps({"茶林": "08:00-17:00"}))).days[0]
        self.assertEqual((state.attempts, state.version), (1, 0))
        self.assertEqual((d.start_time, d.timeline.total_minutes), ("09:00", 130))
        self.assertIn("description_time_unknown", {w.code for w in d.warnings})

    async def test_evening_last_stop_moves_only_a_flexible_unlocked_day(self):
        for guard in ("none", "fixed", "locked", "explicit", "closed"):
            with self.subTest(guard=guard):
                draft = flexible_day(attraction("水族馆", visit_duration=150), attraction("街区", visit_duration=90),
                                     attraction("江边", visit_window=window("傍晚"), visit_duration=60))
                first = draft.days[0]
                first.flexible_start = guard != "fixed"
                first.attractions[0].locked = guard == "locked"
                if guard == "explicit":
                    first.attractions[1].visit_window = window("上午", explicit=True)
                maps = Maps({"街区": "09:00-14:00"} if guard == "closed" else {}, travel=20)
                state = review(draft)
                d = (await Supervisor().run(state, maps)).days[0]
                if guard == "none":
                    self.assertEqual((d.start_time, d.attractions[-1].estimated_arrival), ("11:50", "16:30"))
                    self.assertEqual(d.timeline.status, "PASS")
                    self.assertIn("水族馆", state.changes[0])
                    self.assertEqual(maps.lookups.count("街区"), 2)
                else:
                    self.assertEqual(d.start_time, "09:00")
                    self.assertIn("description_time_unknown", {w.code for w in d.warnings})
                    self.assertEqual(state.version, 0)

    async def test_unsafe_description_shift_rejected_once(self):
        for reason in ("previous_day_departure", "busy_day"):
            dawn = reason == "previous_day_departure"
            draft = flexible_day(attraction("公园", visit_window=window("清晨" if dawn else "夜间"),
                                            visit_duration=60 if dawn else 190))
            maps = Maps({"公园": "07:30-19:00"} if dawn else {}, travel=470)
            if dawn:
                draft.days[0].start_anchor = "景山公园"
                maps.anchor = AsyncMock(return_value=Location(longitude=116.41, latitude=39.91))
            state = review(draft)
            d = (await Supervisor().run(state, maps)).days[0]
            self.assertEqual((state.attempts, state.version, state.cross_attempts), (1, 0, 0))
            self.assertEqual(d.start_time, "09:00")
            self.assertIn("description_time_unknown", {w.code for w in d.warnings})
            self.assertNotIn(reason, {w.code for w in d.warnings})

    def test_only_merge_verified_hotspot_duplicate(self):
        a = dict(name="外滩", id="A", cityname="上海市", adname="黄浦区",
                 typecode="110200", location="121.492127,31.233516")
        b = dict(a, id="B", typecode="190700", location="121.492308,31.233383")
        def resolve(second):
            return same_place_id([a,second], "外滩", "上海", b["location"], "A", a["location"])
        self.assertEqual(resolve(b), "A")
        for other in [dict(b,typecode="110200"), dict(b,adname="浦东新区"), dict(b,location="121.53,31.25")]:
            self.assertNotEqual(resolve(other), "A")

    def test_named_station_plaza_not_nearby_parking(self):
        name = "乌鲁木齐站北广场"
        row = dict(name=name,id="a",typecode="110105",location="87.53,43.84")
        parking = dict(row,name=name+"地下停车场",id="b",typecode="150904")
        self.assertEqual(map_candidates([parking,row], name, "乌鲁木齐")[0], "a")
        self.assertIsNone(map_candidates([parking], name, "乌鲁木齐")[1])

    def test_season_and_weekday_overlap(self):
        hours = "周一 全天关闭；1月至3月,11月至12月 周二至周日 08:00-17:00 最晚进入16:30；4月至10月 周二至周日 08:00-18:00"
        self.assertEqual(visit_schedule(hours,"",date(2026,12,21),None), ([],None))
        self.assertEqual(visit_schedule(hours,"",date(2026,12,23),None), ([(480,1020)],990))
        self.assertIsNone(visit_schedule(hours+"；节假日除外","",date(2026,12,23),None)[0])
        self.assertIsNone(visit_schedule("12月至次年1月 09:00-12:00；11月至12月 08:00-17:00",
                                         "",date(2026,12,23),None)[0])

