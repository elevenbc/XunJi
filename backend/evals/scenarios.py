"""Fixed trip inputs and simulated provider responses, not live visitor information."""

import json
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby

from app.models.schemas import TripRequest, WeatherInfo


@dataclass(frozen=True)
class Stop:
    name: str
    lon: float
    lat: float
    hours: str = "08:00-18:00"
    minutes: int = 60
    locked: bool = False

    @property
    def location(self):
        return {"longitude": self.lon, "latitude": self.lat}

    def attraction(self, city):
        return {"name": self.name, "address": city + "市", "location": self.location,
                "visit_duration": self.minutes, "description": f"游览{self.name}", "locked": self.locked}


@dataclass(frozen=True)
class EvalScenario:
    id: str
    title: str
    city: str
    preference: str
    days: tuple[tuple[Stop, ...], ...]
    start: date = date(2026, 10, 17)  # Saturday
    expected_warning: tuple[str, str] | None = None  # code, affected stop
    pair: tuple[str, str] | None = None
    rainy_indoor: str = ""
    transfer: tuple[int, str] | None = None
    long_leg: tuple[str, str] | None = None
    replacement: Stop | None = None
    no_cookie: bool = False
    forged: bool = False
    malformed: bool = False
    expect_cluster: bool = False
    expect_saving: bool = False
    itinerary: tuple[tuple[str, str, str, str], ...] = ()  # city, zone, base, type
    notes: str = ""
    duplicate: bool = False
    snow: bool = False

    def city_at(self, index):
        if self.itinerary:
            return self.itinerary[index][0]
        return self.transfer[1] if self.transfer and index >= self.transfer[0] else self.city

    def date_at(self, index):
        return (self.start + timedelta(days=index)).isoformat()

    def request(self):
        if self.itinerary:
            return TripRequest(city=self.city, travel_days=len(self.days), start_date=self.date_at(0),
                               end_date=self.date_at(len(self.days)-1), preferences=[self.preference],
                               scope="province" if self.city == "新疆" else "city", free_text_input=self.notes,
                               transportation="自驾" if self.city == "新疆" else "公共交通", accommodation="酒店")
        cities = (self.city_at(i) for i in range(len(self.days)))
        return TripRequest(
            cities=[{"city": city, "days": len(list(group))} for city, group in groupby(cities)],
            start_date=self.date_at(0), end_date=self.date_at(len(self.days) - 1),
            travel_days=len(self.days), preferences=[self.preference],
            transportation="公共交通", accommodation="经济型酒店",
        )

    def forecasts(self, city):
        return [WeatherInfo(city=city, date=self.date_at(i), day_temp=23, night_temp=16,
                            day_weather="中雨" if self.rainy_indoor else "晴", night_weather="多云")
                for i in range(len(self.days)) if self.city_at(i) == city]

    def raw_output(self) -> str:
        days = []
        for i, stops in enumerate(self.days):
            city = self.city_at(i)
            moving = bool(self.transfer and i == self.transfer[0])
            days.append({
                "day_index": i, "date": self.date_at(i), "city": city,
                "is_transfer_day": moving, "transfer_info": "北京西至西安北，高铁约5小时" if moving else "",
                "description": self.preference, "transportation": "公共交通", "accommodation": "市中心",
                "attractions": [s.attraction(city) for s in stops],
            })
        if self.forged:
            first = days[0]["attractions"][0]
            first["sources"] = [{"kind": "xhs", "title": "模型捏造", "url": "https://forged.invalid/1",
                                 "fetched_at": "2026-10-01"}]
            first["location"] = {"longitude": 0, "latitude": 0}
        payload = {"days": days, "overall_suggestions": "提前预约",
                   "budget": {"total_transportation": 84, "total_inter_city_transport": 515 if self.transfer else 0}}
        raw = json.dumps(payload, ensure_ascii=False)
        if self.malformed:
            raw = raw.replace('"total_transportation": 84', '"total_transportation": (30 + 12) * 2')
            raw = raw.replace("提前预约", '试试"一盅两件"早茶')
        return raw


SCENARIOS = (
    EvalScenario("beijing_culture_closed_monday", "北京历史文化与周一闭馆", "北京", "历史文化", (
        (Stop("故宫博物院", 116.397, 39.918, "周一闭馆；周二至周日 08:30-17:00", 150),
         Stop("景山公园", 116.397, 39.925)),
        (Stop("天坛公园", 116.413, 39.883), Stop("先农坛", 116.389, 39.878)),
        (Stop("颐和园", 116.275, 39.999), Stop("圆明园", 116.303, 40.009)),
    ), start=date(2026, 10, 19), expected_warning=("closed_day", "故宫博物院")),

    EvalScenario("xian_tang_graphrag_backtrack", "西安唐文化与顺路组合", "西安", "唐文化", (
        (Stop("大雁塔", 108.965, 34.219), Stop("钟楼", 108.947, 34.261),
         Stop("大唐不夜城", 108.965, 34.212)),
        (Stop("鼓楼", 108.943, 34.262), Stop("陕西历史博物馆", 108.955, 34.224),
         Stop("回民街", 108.942, 34.264)),
        (Stop("大明宫国家遗址公园", 108.961, 34.291), Stop("含元殿遗址", 108.961, 34.285)),
    ), pair=("大雁塔", "大唐不夜城"), expect_saving=True),

    EvalScenario("chengdu_rainy_indoor_family", "成都亲子雨天室内召回", "成都", "亲子", (
        (Stop("成都博物馆", 104.064, 30.657), Stop("四川科技馆", 104.066, 30.662)),
        (Stop("金沙遗址博物馆", 104.012, 30.684), Stop("杜甫草堂", 104.028, 30.660)),
        (Stop("人民公园", 104.057, 30.658), Stop("宽窄巷子", 104.055, 30.663)),
    ), rainy_indoor="成都博物馆"),

    EvalScenario("shanghai_weekend_dense", "上海密集周末", "上海", "城市漫步", (
        (Stop("外滩", 121.490, 31.239), Stop("静安寺", 121.446, 31.223),
         Stop("豫园", 121.493, 31.227), Stop("上海展览中心", 121.454, 31.225),
         Stop("南京路步行街", 121.480, 31.236)),
        (Stop("上海中心大厦", 121.506, 31.233), Stop("上海博物馆", 121.475, 31.230),
         Stop("东方明珠", 121.500, 31.240), Stop("人民广场", 121.475, 31.233)),
    ), expect_saving=True),

    EvalScenario("hangzhou_cross_day_cluster", "杭州西湖与西溪跨日聚类", "杭州", "湖光山色", (
        (Stop("断桥残雪", 120.148, 30.260), Stop("西溪湿地周家村", 120.061, 30.266)),
        (Stop("白堤", 120.141, 30.257), Stop("西溪湿地深潭口", 120.067, 30.276)),
    ), expect_cluster=True, expect_saving=True),

    EvalScenario("beijing_xian_multicity", "北京至西安城际预算", "北京", "古都", (
        (Stop("天安门广场", 116.397, 39.903), Stop("北海公园", 116.389, 39.925),
         Stop("国家博物馆", 116.402, 39.905)),
        (Stop("什刹海", 116.385, 39.940), Stop("恭王府", 116.386, 39.937)),
        (Stop("西安城墙永宁门", 108.948, 34.253), Stop("书院门", 108.951, 34.253)),
        (Stop("兵马俑", 109.278, 34.385), Stop("华清宫", 109.213, 34.365)),
        (Stop("大唐芙蓉园", 108.977, 34.213), Stop("大雁塔", 108.965, 34.219)),
    ), transfer=(2, "西安")),

    EvalScenario("nanjing_evidence_sanitization", "南京古迹来源校验", "南京", "古迹", (
        (Stop("中山陵", 118.849, 32.064), Stop("总统府", 118.798, 32.045),
         Stop("明孝陵", 118.832, 32.059)),
        (Stop("夫子庙", 118.789, 32.021), Stop("老门东", 118.787, 32.012)),
    ), forged=True),

    EvalScenario("chongqing_long_travel_alert", "重庆长途通勤告警", "重庆", "山城", (
        (Stop("解放碑", 106.577, 29.558), Stop("大足石刻", 105.794, 29.748, minutes=120)),
        (Stop("洪崖洞", 106.581, 29.563), Stop("朝天门", 106.588, 29.568)),
    ), long_leg=("解放碑", "大足石刻"), expected_warning=("long_transfer", "大足石刻")),

    EvalScenario("suzhou_split_hours_insufficient", "苏州园林分段开放", "苏州", "园林", (
        (Stop("拙政园", 120.629, 31.325, "08:00-10:30,13:00-17:00", 120),
         Stop("狮子林", 120.628, 31.322)),
        (Stop("留园", 120.592, 31.316), Stop("西园寺", 120.588, 31.317)),
    ), expected_warning=("insufficient_visit_time", "拙政园")),

    EvalScenario("xiamen_no_cookie_fallback", "厦门无 Cookie 高德回退", "厦门", "环岛漫游", (
        (Stop("厦门大学", 118.102, 24.437), Stop("曾厝垵", 118.134, 24.436),
         Stop("南普陀寺", 118.097, 24.441)),
        (Stop("沙坡尾", 118.089, 24.441), Stop("演武大桥观景平台", 118.092, 24.435)),
    ), no_cookie=True),

    EvalScenario("guangzhou_malformed_json_recovery", "广州美食与 JSON 修复", "广州", "美食", (
        (Stop("上下九步行街", 113.245, 23.114), Stop("北京路步行街", 113.268, 23.124),
         Stop("陶陶居第十甫店", 113.241, 23.114)),
        (Stop("沙面", 113.240, 23.109), Stop("永庆坊", 113.235, 23.116)),
    ), malformed=True),

    EvalScenario("changsha_locked_replan", "长沙周末锁定重规划", "长沙", "周末休闲", (
        (Stop("岳麓书院", 112.944, 28.180), Stop("橘子洲", 112.962, 28.194, locked=True),
         Stop("太平老街", 112.971, 28.194)),
        (Stop("湖南博物院", 112.994, 28.218), Stop("烈士公园", 112.998, 28.217)),
    ), replacement=Stop("坡子街", 112.971, 28.191)),
)


HUB = "乌鲁木齐天山机场"
STAGED_SCENARIOS = (
    EvalScenario("xinjiang_winter_loop", "新疆冬季九天自驾与落脚点召回", "新疆", "雪景", (
        (), (), (Stop("禾木村", 87.44, 48.57), Stop("吉克普林滑雪场", 87.5, 48.58)),
        (Stop("喀纳斯月亮湾", 87.05, 48.66), Stop("白哈巴村", 86.78, 48.69)),
        (Stop("喀纳斯湖", 87.04, 48.80),), (), (Stop("赛里木湖", 81.18, 44.60),), (), (),
    ), start=date(2026, 12, 29), notes=f"{HUB}为起终点，重点喀纳斯和赛里木湖，想去禾木、白哈巴，体验滑雪，不要购物",
        itinerary=(
            ("乌鲁木齐", "市区", "乌鲁木齐", "arrival"), ("阿勒泰地区", "布尔津", "布尔津", "transfer"),
            ("阿勒泰地区", "禾木", "禾木", "mixed"), ("阿勒泰地区", "喀纳斯", "贾登峪", "mixed"),
            ("阿勒泰地区", "喀纳斯", "布尔津", "mixed"), ("克拉玛依", "克拉玛依", "克拉玛依", "transfer"),
            ("博乐", "赛里木湖", "博乐", "mixed"), ("乌鲁木齐", "乌鲁木齐", "乌鲁木齐", "transfer"),
            ("乌鲁木齐", "机场", "", "departure"),
        )),
    EvalScenario("duplicate_patch", "跨日重复景点的局部替换", "北京", "历史", (
        (Stop("故宫博物院", 116.397, 39.918),), (Stop("景山公园", 116.397, 39.925),),
    ), itinerary=(("北京", "东城", "东城", "sightseeing"), ("北京", "东城", "", "departure")),
        notes="北京南站为起终点", duplicate=True),
    EvalScenario("snow_graph", "雪天滑雪召回与跨区共现", "阿勒泰", "滑雪", (
        (Stop("将军山滑雪场", 88.15, 47.88),),
    ), start=date(2026, 12, 29), itinerary=(("阿勒泰", "将军山", "", "sightseeing"),), snow=True),
)
