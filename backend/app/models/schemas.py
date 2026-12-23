"""数据模型定义"""

from typing import List, Literal, Optional, Union
from pydantic import BaseModel, Field, field_validator, model_validator
from datetime import date


# ============ 请求模型 ============

class CityStay(BaseModel):
    """单城市停留配置"""
    city: str = Field(..., description="城市名称")
    days: int = Field(..., description="在该城市停留天数", ge=1, le=30)


class TimingPolicy(BaseModel):
    meal_minutes: int = Field(default=45, ge=0, le=180)
    rest_minutes: int = Field(default=15, ge=0, le=120)
    max_driving_minutes: Optional[int] = Field(default=None, ge=1, le=1440)
    max_day_minutes: Optional[int] = Field(default=None, ge=1, le=1440)


class TripAccess(BaseModel):
    mode: Literal["full", "visits"] = "full"
    origin: str = Field(default="", max_length=160)
    destination: str = Field(default="", max_length=160)

    @field_validator("origin", "destination")
    @classmethod
    def clean_place(cls, value):
        return " ".join(value.split())

    @model_validator(mode="after")
    def check_scope(self):
        if self.mode == "visits" and (self.origin or self.destination):
            raise ValueError("仅计算游览范围时不能同时指定外部接驳点")
        return self


class TripRequest(BaseModel):
    """旅行规划请求"""
    compare_routes: bool = False
    access: TripAccess = Field(default_factory=TripAccess)
    flexible_start: bool = True
    first_arrival: Optional[str] = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    timing: TimingPolicy = Field(default_factory=TimingPolicy)
    scope: Literal["auto", "city", "province", "region"] = "auto"
    route_mode: Literal["auto", "strict_stays", "regional_loop"] = "auto"
    city: str = Field(default="", description="目的地城市(单城市兼容)", example="北京")
    cities: List[CityStay] = Field(default=[], description="多城市行程配置")
    start_date: str = Field(..., description="开始日期 YYYY-MM-DD", example="2025-06-01")
    end_date: str = Field(..., description="结束日期 YYYY-MM-DD", example="2025-06-03")
    travel_days: int = Field(..., description="旅行天数", ge=1, le=30, example=3)
    transportation: str = Field(..., description="交通方式", example="公共交通")
    accommodation: str = Field(..., description="住宿偏好", example="经济型酒店")
    preferences: List[str] = Field(default=[], description="旅行偏好标签", example=["历史文化", "美食"])
    free_text_input: Optional[str] = Field(default="", description="额外要求", example="希望多安排一些博物馆")
    language: Optional[str] = Field(default="zh", description="输出语言(zh/en/ja)", example="en")
    user_id: Optional[str] = Field(default="", description="用户唯一标识(前端生成,用于记忆库)")

    @model_validator(mode='after')
    def normalize_cities(self):
        """兼容处理: 如果只填了 city 没填 cities, 自动转换"""
        if not self.cities and self.city:
            self.cities = [CityStay(city=self.city, days=self.travel_days)]
        if self.cities and not self.city:
            self.city = self.cities[0].city
        return self

    class Config:
        json_schema_extra = {
            "example": {
                "city": "北京",
                "cities": [{"city": "北京", "days": 2}, {"city": "西安", "days": 3}],
                "start_date": "2025-06-01",
                "end_date": "2025-06-05",
                "travel_days": 5,
                "transportation": "公共交通",
                "accommodation": "经济型酒店",
                "preferences": ["历史文化", "美食"],
                "free_text_input": "希望多安排一些博物馆"
            }
        }


class POISearchRequest(BaseModel):
    """POI搜索请求"""
    keywords: str = Field(..., description="搜索关键词", example="故宫")
    city: str = Field(..., description="城市", example="北京")
    citylimit: bool = Field(default=True, description="是否限制在城市范围内")


class RouteRequest(BaseModel):
    """路线规划请求"""
    origin_address: str = Field(..., description="起点地址", example="北京市朝阳区阜通东大街6号")
    destination_address: str = Field(..., description="终点地址", example="北京市海淀区上地十街10号")
    origin_city: Optional[str] = Field(default=None, description="起点城市")
    destination_city: Optional[str] = Field(default=None, description="终点城市")
    route_type: str = Field(default="walking", description="路线类型: walking/driving/transit")


# ============ 响应模型 ============

class Location(BaseModel):
    """地理位置"""
    longitude: float = Field(..., description="经度")
    latitude: float = Field(..., description="纬度")


class SourceReference(BaseModel):
    """由采集端记录的出处，不将模型生成的 URL 当作证据。"""
    kind: Literal["xhs", "amap", "note"]
    title: str
    url: str
    fetched_at: str


class OpeningHoursInfo(BaseModel):
    provider: Literal["amap"] = "amap"
    weekly_text: str = ""
    today_text: str = ""
    fetched_at: str = ""
    status: Literal["available", "unknown"] = "unknown"


class TripWarning(BaseModel):
    code: str
    message: str
    severity: Literal["warning", "info"] = "warning"
    attraction_index: Optional[int] = None


class VisitWindow(BaseModel):
    label: str = Field(max_length=32)
    earliest: int = Field(ge=0, lt=1440)
    latest: int = Field(ge=0, lt=1440)
    explicit: bool = True


class Attraction(BaseModel):
    """景点信息"""
    candidate_id: str = ""
    retrieval_channels: List[str] = Field(default_factory=list)
    visit_window: Optional[VisitWindow] = None
    follows: List[str] = Field(default_factory=list, max_length=20)
    visit_id: str = Field(default="", max_length=80, description="行程内单次游览标识，独立于地点和排序")
    name: str = Field(..., description="景点名称")
    address: str = Field(..., description="地址")
    location: Location = Field(..., description="经纬度坐标")
    visit_duration: int = Field(..., description="建议游览时间(分钟)")
    description: str = Field(..., description="景点描述")
    category: Optional[str] = Field(default="景点", description="景点类别")
    rating: Optional[float] = Field(default=None, description="评分")
    photos: Optional[List[str]] = Field(default_factory=list, description="景点图片URL列表")
    poi_id: Optional[str] = Field(default="", description="POI ID")
    image_url: Optional[str] = Field(default=None, description="图片URL")
    ticket_price: float = Field(default=0, ge=0, description="预估门票价格(元)")
    reservation_required: Optional[bool] = Field(default=False, description="是否需要提前预约")
    reservation_tips: Optional[str] = Field(default="", description="预约提示信息")
    name_zh: str = ""
    locked: bool = False
    sources: List[SourceReference] = Field(default_factory=list)
    ticket_price_source: Literal["estimated", "manual"] = "estimated"
    opening_hours: OpeningHoursInfo = Field(default_factory=OpeningHoursInfo)
    estimated_arrival: Optional[str] = None
    estimated_departure: Optional[str] = None
    travel_minutes: Optional[int] = None
    leg_mode: str = ""
    travel_source: Literal["amap", "unknown"] = "unknown"


class Meal(BaseModel):
    """餐饮信息"""
    type: str = Field(..., description="餐饮类型: breakfast/lunch/dinner/snack")
    name: str = Field(..., description="餐饮名称")
    address: Optional[str] = Field(default=None, description="地址")
    location: Optional[Location] = Field(default=None, description="经纬度坐标")
    description: Optional[str] = Field(default=None, description="描述")
    poi_id: Optional[str] = ""
    sources: List[SourceReference] = Field(default_factory=list)
    estimated_cost: float = Field(default=0, ge=0, description="预估费用(元)")


class Hotel(BaseModel):
    """酒店信息"""
    name: str = Field(..., description="酒店名称")
    address: str = Field(default="", description="酒店地址")
    location: Optional[Location] = Field(default=None, description="酒店位置")
    price_range: str = Field(default="", description="价格范围")
    rating: str = Field(default="", description="评分")
    distance: str = Field(default="", description="距离景点距离")
    type: str = Field(default="", description="酒店类型")
    poi_id: Optional[str] = ""
    sources: List[SourceReference] = Field(default_factory=list)
    estimated_cost: float = Field(default=0, ge=0, description="预估费用(元/晚)")


class RouteEndpoint(BaseModel):
    role: Literal["hotel", "hub", "place", "none"] = "none"
    display_name: str = ""
    poi_name: str = ""
    poi_id: str = ""
    location: Optional[Location] = None
    status: Literal["verified", "pending", "conflict", "not_required"] = "not_required"
    reason: str = ""
    candidates: List[str] = Field(default_factory=list)
    travel_status: Literal["verified", "estimated", "pending", "not_required"] = "pending"


class DayTimeline(BaseModel):
    origin: Optional[RouteEndpoint] = None
    destination: Optional[RouteEndpoint] = None
    status: Literal["PASS", "WARN_UNVERIFIED", "FAIL_HARD"] = "WARN_UNVERIFIED"
    suggested_departure: Optional[str] = None
    estimated_finish: Optional[str] = None
    inbound_minutes: Optional[int] = None
    outbound_minutes: Optional[int] = None
    travel_minutes: Optional[int] = None
    break_minutes: int = 0
    total_minutes: Optional[int] = None


AnchorSource = Literal["legacy", "form", "notes", "generated", "pending", "visits", "edited"]


class DayPlan(BaseModel):
    """单日行程"""
    date: str = Field(..., description="日期 YYYY-MM-DD")
    day_index: int = Field(..., description="第几天(从0开始)")
    city: str = Field(default="", description="当日所在城市")
    day_type: Literal["sightseeing", "transfer", "mixed", "arrival", "departure", "rest"] = "sightseeing"
    zone: str = ""
    overnight_zone: str = ""
    start_anchor: Optional[str] = None
    end_anchor: Optional[str] = None
    start_source: AnchorSource = "legacy"
    end_source: AnchorSource = "legacy"
    flexible_start: bool = False
    is_transfer_day: bool = Field(default=False, description="是否为城际移动日")
    transfer_info: Optional[str] = Field(default="", description="城际交通信息")
    description: str = Field(..., description="当日行程描述")
    requested_transport: str = ""
    transportation: str = Field(..., description="交通方式")
    accommodation: str = Field(..., description="住宿")
    accommodation_cost: float = Field(default=0, ge=0, description="未选具体酒店时的每晚估价")
    hotel: Optional[Hotel] = Field(default=None, description="推荐酒店")
    attractions: List[Attraction] = Field(default=[], description="景点列表")
    meals: List[Meal] = Field(default=[], description="餐饮列表")
    start_time: str = Field(default="09:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    timing: TimingPolicy = Field(default_factory=TimingPolicy)
    timeline: Optional[DayTimeline] = None
    # 等待开放等额外缓冲按景点位置记录，避免更改首站抵达时刻。
    wait_before: dict[int, int] = Field(default_factory=dict)
    warnings: List[TripWarning] = Field(default_factory=list)
    schedule_checked_at: str = ""
    schedule_stale: bool = True

    @field_validator("wait_before")
    @classmethod
    def validate_waits(cls, waits):
        if any(i < 0 or i >= 20 or not 0 <= minutes <= 180 for i, minutes in waits.items()):
            raise ValueError("等待时间或景点位置无效")
        return waits

    @field_validator("date")
    @classmethod
    def validate_date(cls, value: str) -> str:
        date.fromisoformat(value)
        return value


class WeatherInfo(BaseModel):
    """天气信息"""
    date: str = Field(..., description="日期 YYYY-MM-DD")
    city: str = Field(default="", description="所在城市")
    day_weather: str = Field(default="", description="白天天气")
    night_weather: str = Field(default="", description="夜间天气")
    day_temp: Union[int, str] = Field(default=0, description="白天温度")
    night_temp: Union[int, str] = Field(default=0, description="夜间温度")
    wind_direction: str = Field(default="", description="风向")
    wind_power: str = Field(default="", description="风力")

    @field_validator('day_temp', 'night_temp', mode='before')
    @classmethod
    def parse_temperature(cls, v):
        """解析温度,移除°C等单位"""
        if v is None:
            return 0
        if isinstance(v, str):
            # 移除°C, ℃等单位符号
            v = v.replace('°C', '').replace('℃', '').replace('°', '').strip()
            try:
                return int(v)
            except ValueError:
                return 0
        return v


class Budget(BaseModel):
    """预算信息"""
    total_attractions: float = Field(default=0, ge=0, description="景点门票总费用")
    total_hotels: float = Field(default=0, ge=0, description="酒店总费用")
    total_meals: float = Field(default=0, ge=0, description="餐饮总费用")
    total_transportation: float = Field(default=0, ge=0, description="交通总费用")
    total_inter_city_transport: float = Field(default=0, ge=0, description="城际交通总费用")
    total: float = Field(default=0, ge=0, description="总费用")


class RouteMetrics(BaseModel):
    route_id: Literal["primary", "alternative"]
    conflicts: int
    missing: list[str]
    unknown: int
    unsourced: int
    peak_minutes: Optional[int]
    distance_km: float


class RouteComparison(BaseModel):
    compared_at: float
    rule_version: int = 1
    options: list[RouteMetrics]
    recommended: Optional[str]
    selected: str


# Positional, compact context for comparing a historical decision with a later draft.
StayBasis = tuple[str, float | None, float | None]
StopBasis = tuple[str, str, float, float, int, int]
DayBasis = tuple[str, str, str, str, str, StayBasis | None, StayBasis | None, list[StopBasis], list[str]]


class DecisionRecord(BaseModel):
    """Historical facts about an accepted change, never generated by the language model."""
    id: str
    kind: Literal["repair", "structure"]
    revision: int = 1
    visit_ids: list[str]
    day_indices: list[int]
    codes: list[str]
    evidence: list[str]
    summary: str
    before: list[str]
    after: list[str]
    basis: list[DayBasis] = Field(default_factory=list)
    checked_at: str = ""
    before_count: int
    after_count: int


class PlanningReport(BaseModel):
    """Public execution counters, without prompts, credentials or internal messages."""
    elapsed_ms: int = 0
    stage_ms: dict[str, int] = Field(default_factory=dict)
    llm_calls: int = 0
    tokens: int = 0
    graph_hits: int = 0
    gap_queries: int = 0
    gap_hits: int = 0
    candidates: int = 0
    verified_legs: int = 0
    review_attempts: int = 0
    review_accepted: int = 0
    unverified: int = 0
    conflicts: int = 0
    selected_route: str = ""
    comparison_ms: int = 0
    comparison_tokens: int = 0
    comparison: Optional[RouteComparison] = None


class TripPlan(BaseModel):
    """旅行计划"""
    decisions: list[DecisionRecord] = Field(default_factory=list)
    scope: str = "city"
    route_mode: str = "urban"
    planning_brief: Optional[dict] = None
    planning_report: Optional[PlanningReport] = None
    focus_notes: str = Field(default="", description="用户核心备注原文")
    collection_notices: List[str] = Field(default_factory=list, description="采集降级提示")
    city: str = Field(..., description="主城市(兼容)/首个城市")
    cities: List[str] = Field(default=[], description="所有途经城市列表")
    start_date: str = Field(..., description="开始日期")
    end_date: str = Field(..., description="结束日期")
    days: List[DayPlan] = Field(..., description="每日行程")
    weather_info: List[WeatherInfo] = Field(default=[], description="天气信息")
    overall_suggestions: str = Field(..., description="总体建议")
    budget: Optional[Budget] = Field(default=None, description="预算信息")


# ============ 知识图谱数据模型 ============

class GraphNode(BaseModel, extra="allow"):
    """图谱节点"""
    id: str = Field(..., description="节点ID")
    name: str = Field(..., description="节点名称")
    category: int = Field(default=0, description="分类索引")
    symbolSize: int = Field(default=30, description="节点大小")
    itemStyle: Optional[dict] = Field(default=None, description="节点样式")
    value: Optional[str] = Field(default="", description="附加信息")


class GraphEdge(BaseModel, extra="allow"):
    """图谱边"""
    source: str = Field(..., description="源节点ID")
    target: str = Field(..., description="目标节点ID")
    label: str = Field(default="", description="关系标签")


class GraphCategory(BaseModel):
    """图谱分类"""
    name: str = Field(..., description="分类名称")


class KnowledgeGraphData(BaseModel):
    """知识图谱数据"""
    nodes: List[GraphNode] = Field(default=[], description="节点列表")
    edges: List[GraphEdge] = Field(default=[], description="边列表")
    categories: List[GraphCategory] = Field(default=[], description="分类列表")


class TripPlanResponse(BaseModel):
    """旅行计划响应"""
    success: bool = Field(..., description="是否成功")
    message: str = Field(default="", description="消息")
    plan_id: Optional[str] = Field(default=None, description="计划ID（与后端任务ID对齐）")
    data: Optional[TripPlan] = Field(default=None, description="旅行计划数据")
    graph_data: Optional[KnowledgeGraphData] = Field(default=None, description="知识图谱数据")
    revision: int = 1


class TripSaveRequest(BaseModel):
    plan: TripPlan
    expected_revision: int = Field(default=1, ge=1)


class TripDayRequest(TripSaveRequest):
    day_index: int = Field(..., ge=0, description="days 数组索引")
    instruction: str = Field(default="", max_length=2000)


class ImpactRequest(TripSaveRequest):
    day_indices: list[int] = Field(min_length=1, max_length=30)


class POIInfo(BaseModel):
    """POI信息"""
    id: str = Field(..., description="POI ID")
    name: str = Field(..., description="名称")
    type: str = Field(..., description="类型")
    address: str = Field(..., description="地址")
    location: Location = Field(..., description="经纬度坐标")
    adcode: Optional[str] = None
    typecode: Optional[str] = None
    cityname: Optional[str] = None
    adname: Optional[str] = None
    pname: Optional[str] = None
    tel: Optional[str] = Field(default=None, description="电话")


class POISearchResponse(BaseModel):
    """POI搜索响应"""
    success: bool = Field(..., description="是否成功")
    message: str = Field(default="", description="消息")
    data: List[POIInfo] = Field(default=[], description="POI列表")


class RouteInfo(BaseModel):
    """路线信息"""
    distance: float = Field(..., description="距离(米)")
    duration: int = Field(..., description="时间(秒)")
    route_type: str = Field(..., description="路线类型")
    description: str = Field(..., description="路线描述")


class RouteResponse(BaseModel):
    """路线规划响应"""
    success: bool = Field(..., description="是否成功")
    message: str = Field(default="", description="消息")
    data: Optional[RouteInfo] = Field(default=None, description="路线信息")


class WeatherResponse(BaseModel):
    """天气查询响应"""
    success: bool = Field(..., description="是否成功")
    message: str = Field(default="", description="消息")
    data: List[WeatherInfo] = Field(default=[], description="天气信息")


# ============ 错误响应 ============

class ErrorResponse(BaseModel):
    """错误响应"""
    success: bool = Field(default=False, description="是否成功")
    message: str = Field(..., description="错误消息")
    error_code: Optional[str] = Field(default=None, description="错误代码")


# ============ AI 行程问答模型 ============

class ChatMessage(BaseModel):
    """单条对话消息"""
    role: str = Field(..., description="角色: user / assistant")
    content: str = Field(..., description="消息内容")


class TripChatRequest(BaseModel):
    """行程问答请求"""
    message: str = Field(..., description="用户提问内容")
    trip_plan: dict = Field(..., description="当前旅行计划(JSON对象)")
    history: Optional[List[ChatMessage]] = Field(default=[], description="历史对话记录")


class TripChatResponse(BaseModel):
    """行程问答响应"""
    success: bool = Field(default=True, description="是否成功")
    reply: str = Field(..., description="AI回复内容")


class CopilotDiffItem(BaseModel):
    day_index: int
    action: str
    description: str
    before: Optional[str] = None
    after: Optional[str] = None


class CopilotDiff(BaseModel):
    summary: str
    changes: List[CopilotDiffItem]
    budget_before: float
    budget_after: float
    budget_delta: float
    distance_before_km: float
    distance_after_km: float


class CopilotRequest(BaseModel):
    message: str
    trip_plan: dict
    history: List[ChatMessage] = Field(default_factory=list)
    plan_id: Optional[str] = None


class CopilotResponse(TripChatResponse):
    proposed_plan: Optional[TripPlan] = None
    proposed_graph: Optional[dict] = None
    diff: Optional[CopilotDiff] = None
    rejected_actions: List[str] = Field(default_factory=list)
