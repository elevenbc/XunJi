"""Offline production-bundle checks. Run python -m evals.graph_ui after npm run build."""
import argparse
import json
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from app.models.schemas import (
    Attraction, DayPlan, DayTimeline, DecisionRecord, Hotel, PlanningReport, RouteComparison,
    SourceReference, TripPlan, TripWarning,
)
from app.services.decisions import _basis, ensure_visits
from app.services.knowledge_graph_service import build_knowledge_graph

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
URL = "http://trip.test/result?plan_id=demo"


def fixture(long=False):
    days = []
    for i in range(30 if long else 6):
        names = ([f"站点{i}-{j}" for j in range(20)] if long else
                 [["景山"], ["故宫"], [], [], ["东湖"], ["东湖"]][i])
        stops = [Attraction(name=name, address="示例", location=dict(longitude=116.4, latitude=39.9),
                            description="离线样本", visit_duration=90, sources=[SourceReference(
                                kind="note", title=f"资料-{i+1}-{j+1}", url="", fetched_at="2026-10-01")])
                 for j, name in enumerate(names)]
        days.append(DayPlan(
            day_index=i, date=str(date(2026, 10, 19) + timedelta(days=i)), city="北京",
            attractions=stops, description="", transportation="自驾", accommodation="", schedule_stale=False,
            hotel=Hotel(name=f"酒店{i+1}", location=dict(longitude=116.3, latitude=39.9)),
            timeline=DayTimeline(inbound_minutes=18, outbound_minutes=25, total_minutes=133, travel_minutes=43),
        ))
    plan = TripPlan(city="北京", start_date=days[0].date, end_date=days[-1].date, days=days,
                    weather_info=[], overall_suggestions="")
    ensure_visits(plan, initial=True)
    days = plan.days
    if not long:
        for i, minutes in [(2, 65), (3, 91)]:
            d = days[i]
            d.is_transfer_day = True
            d.day_type = "transfer"
            d.timeline = DayTimeline(inbound_minutes=minutes, outbound_minutes=0,
                                     travel_minutes=minutes, total_minutes=minutes)
        days[2].start_anchor = "北京南站"
        for i, code, message in [(4, "closed_day", "周五闭馆"), (5, "outside_hours", "超出开放时段")]:
            days[i].warnings = [TripWarning(code=code, message=message, attraction_index=0)]
            days[i].timeline.status = "FAIL_HARD"
        days[5].warnings.append(TripWarning(code="hours_unknown", severity="info", message="夜场待查"))
        plan.decisions = [DecisionRecord(
            id="change", kind="repair", visit_ids=["v1", "v2"], day_indices=[0, 1], codes=["closed_day"],
            summary="互换首两日景点", evidence=["故宫周一闭馆"], before=["10-19 故宫", "10-20 景山"],
            after=["10-19 景山", "10-20 故宫"], before_count=1, after_count=0,
            basis=[_basis(plan, i) for i in (0, 1)])]
        metrics = dict(missing=[], conflicts=2, unknown=1, unsourced=0, distance_km=20)
        plan.planning_report = PlanningReport(selected_route="轻松优先", comparison=RouteComparison(
            compared_at=1790000000, recommended="primary", selected="alternative", options=[
                dict(metrics, route_id="primary", peak_minutes=123),
                dict(metrics, route_id="alternative", peak_minutes=133)]))
    return dict(success=True, plan_id="demo", revision=2, data=plan.model_dump(mode="json"),
                graph_data=build_knowledge_graph(plan))


def open_page(browser, width, data, errors):
    def handle(route):
        u = urlsplit(route.request.url)
        if u.netloc == "trip.test":
            if u.path == "/result":
                return route.fulfill(path=DIST / "index.html", content_type="text/html")
            if u.path.startswith("/assets/"):
                path = (DIST / u.path[1:]).resolve()
                if DIST in path.parents and path.is_file():
                    return route.fulfill(path=path)
        if u.path.endswith("/plans/demo/revisions/1"):
            return route.fulfill(json={**data, "revision": 1})
        if u.path.endswith("/plans/demo/revisions"):
            return route.fulfill(json={"items": [dict(plan_id="demo", revision=1,
                                                      change_summary="初版", created_at="2026-10-01")]})
        if route.request.resource_type == "script":
            return route.abort()
        return route.fulfill(json={"items": [], "data": []})

    page = browser.new_page(viewport={"width": width, "height": 820},
                            has_touch=width < 1000, service_workers="block")
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", handle)
    theme = "dark" if width == 390 else "light"
    page.add_init_script(f"""localStorage.setItem('travel_workbench_theme','{theme}');
      sessionStorage.setItem('planId','demo');
      sessionStorage.setItem('tripPlanResponse', {json.dumps(json.dumps(data, ensure_ascii=False), ensure_ascii=False)});""")
    page.set_default_timeout(6000)
    page.goto(URL)
    page.get_by_role("button", name="查看当天关系").wait_for()
    return page


def btn(container, name):
    return container.get_by_role("button", name=name, exact=True)


def check_width(page):
    overflow = page.evaluate("""() => [document.documentElement, ...document.querySelectorAll(
        'aside, aside section, aside table, aside section > div, aside li')].filter(
        el => el.clientWidth && el.scrollWidth - el.clientWidth > 1).map(el => [el.tagName, el.className,
        el.scrollWidth - el.clientWidth])""")
    assert not overflow, overflow


def contains(scope, *strings):
    text = scope.inner_text()
    for s in strings:
        assert s in text, (s, text[:500])


def replace_hotel(page):
    btn(page, "更换住宿").click()
    field = page.get_by_label("酒店名称", exact=False)
    field.fill("新酒店")
    btn(page, "确认修改").click()
    page.get_by_text("修改影响 · 2 天").wait_for()


def tasks(page, variant):
    """Count scripted actions after a common setup. Assertions use rendered innerText only."""
    timeline = page.locator('[aria-label="每日时间轴"]')
    graph = page.locator('[aria-label="局部关系图"]')
    nav = timeline.locator("nav button")
    counts = []
    for n, day in enumerate([1, 2, 1, 3, 5, 5], start=1):
        nav.nth(day-1).click()
        if n == 1:
            replace_hotel(page)
        clicks = 0

        def act(locator):
            nonlocal clicks
            locator.click()
            clicks += 1

        scope = graph if variant == "B" else timeline
        if variant == "B":
            act(btn(page, "查看当天关系"))
        if n == 1:
            contains(scope, "新酒店", "第 1 天", "第 2 天", "待核实")
            if variant == "B":
                contains(scope, "返程接驳", "出发接驳")
        elif n == 2:
            if variant == "A":
                contains(scope, "酒店2")
                act(nav.nth(2))
            else:
                contains(scope, "酒店2", "独立起点")
            contains(scope, "北京南站")
        elif n == 3:
            summary = scope.locator("summary").filter(has_text="互换首两日景点").first
            if not summary.evaluate("el => el.parentElement.open"):
                act(summary)
            contains(scope, "故宫周一闭馆", "调整前 10-19 故宫", "调整后 10-20 故宫")
        elif n == 4:
            contains(scope, "65 分钟")
            if variant == "A":
                act(nav.nth(3))
            contains(scope, "91 分钟")
        elif n == 5:
            contains(scope, "周五闭馆", "确认冲突")
            if variant == "A":
                act(nav.nth(5))
            else:
                contains(scope.locator("li").filter(has_text="第 6 天"), "超出开放时段", "夜场待查")
            contains(scope, "超出开放时段", "确认冲突", "夜场待查", "待核实")
        else:
            for d in (5, 6):
                if variant == "A":
                    if d == 6:
                        act(nav.nth(5))
                    summary = timeline.locator("article[data-stop] summary").first
                    if not summary.evaluate("el => el.parentElement.open"):
                        act(summary)
                else:
                    act(scope.locator("li").filter(has_text=f"第 {d} 天").get_by_role("button", name="东湖").first)
                contains(scope, f"资料-{d}-1")
                assert f"资料-{11-d}-1" not in scope.inner_text()
        check_width(page)
        counts.append(clicks)
        if variant == "B" and not timeline.is_visible():
            btn(graph, "返回时间轴").click()
        if n == 1:
            btn(page, "撤销上一步").click()
    return counts


def smoke(page, width):
    # Exercise keyboard entry, touch, history isolation and opt-in ECharts.
    timeline = page.locator('[aria-label="每日时间轴"]')
    timeline.locator("nav button").first.click()
    field = timeline.locator('article[data-stop="0"] input[type=number]').first
    field.fill("93")
    field.press("Tab")
    page.get_by_text("修改影响 · 1 天").wait_for()
    btn(page, "路线比较与决策回顾").press("Enter")
    history = page.locator('[aria-label="全程决策回顾"]')
    history.get_by_label("选择回顾范围").select_option("1")
    history.get_by_text("只读版本 1", exact=False).wait_for()
    contains(history, "系统推荐综合安排", "你选择了轻松优先", "123 分钟", "133 分钟")
    check_width(page)
    if width < 1000:
        btn(page, "时间轴").tap()
    assert field.input_value() == "93"
    btn(page, "撤销上一步").click()
    assert field.input_value() == "90"
    timeline.locator("article[data-stop] summary").first.click()
    btn(page, "查看关系").press("Enter")
    page.locator('[aria-label="局部关系图"]').wait_for()
    check_width(page)
    btn(page, "返回时间轴").press("Enter")
    assert page.locator("article[data-stop]:focus").count() == 1
    btn(page, "行程语义图谱" if width > 1000 else "图谱").click()
    btn(page, "全程总览").click()
    check_width(page)
    assert not page.locator("canvas").count()
    btn(page, "完整图谱").click()
    page.locator("canvas").first.wait_for()
    btn(page, "全程总览").click()
    assert not page.locator("canvas").count()


def benchmark(browser, errors):
    data = fixture(long=True)
    page = open_page(browser, 1440, data, errors)
    btn(page, "行程语义图谱").click()
    assert page.locator('[aria-label="按日期浏览行程"] li').count() == 30
    # In-page wall time to the second animation frame. Exclude browser launch, navigation and warmup.
    samples = page.evaluate("""async () => {
      const nav = document.querySelector('[aria-label="图谱视图"]')
      const results = {overview: [], local: []}
      for (let i = 0; i < 23; i++) {
        for (const [index, key] of [[1,'local'], [0,'overview']]) {
          const start = performance.now()
          nav.children[index].click()
          await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))
          if (i >= 3) results[key].push(performance.now() - start)
        }
      }
      return results
    }""")
    overview = page.locator('[aria-label="按日期浏览行程"]')
    stops = overview.locator("li div button").count()
    assert 0 < stops <= 90
    btn(page, "局部关系").click()
    legs = page.locator('[aria-label="相邻路段"] li').count()
    assert 0 < legs <= 4
    assert not page.evaluate("performance.getEntriesByType('resource').some(e => e.name.includes('/echarts-'))")
    print(f"30 days / 600 visits: {len(data['graph_data']['nodes'])} full nodes, {stops} overview stops, "
          f"{legs} local legs, no ECharts request")
    for mode, sample in samples.items():
        sample.sort()
        print(f"{mode} switch (20 samples): P50={sample[9]:.1f} ms, P95={sample[18]:.1f} ms")
    page.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="msedge", help="msedge, chrome or chromium")
    parser.add_argument("--manual", type=int, metavar="WIDTH", help="open the offline fixture for a moderated session")
    args = parser.parse_args()
    if not (DIST / "index.html").exists():
        parser.error("Run npm run build in frontend first")
    errors = []
    data = fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel, headless=not args.manual)
        try:
            if args.manual:
                open_page(browser, args.manual, data, errors)
                input("Offline fixture open. Press Enter to close. ")
                return
            for width in (1440, 390, 320):
                for variant in ("BA" if width == 390 else "AB"):
                    page = open_page(browser, width, data, errors)
                    counts = tasks(page, variant)
                    print(f"{width} {variant}: 6/6, scripted actions {counts}")
                    page.close()
                page = open_page(browser, width, data, errors)
                smoke(page, width)
                page.close()
            benchmark(browser, errors)
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main()
