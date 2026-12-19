import { afterEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia } from 'pinia'
import { nextTick } from 'vue'
import TripWorkbenchView from '../TripWorkbenchView.vue'
import { renderer, TestElement } from './workbenchRenderer'
import { useTripStore } from '@/stores/trip'
import * as api from '@/services/api'
import { cacheTrip, cachedTrip } from '@/platform/tripSession'
import { formatTripAsMarkdown } from '@/utils/exportMarkdown'
import { extractFocusTerms, matchesFocusTerms, parseTravelSuggestions, resolveDayEndpoints } from '@/utils/tripDetails'
import { editDay } from '@/components/workbench/dayEdits'
import type { CopilotResponse, TripPlanResponse } from '@/types'

const chart = vi.hoisted(() => ({
  setOption: vi.fn(), dispatchAction: vi.fn(), on: vi.fn(), dispose: vi.fn(),
}))
vi.mock('echarts', () => ({ init: () => chart }))
const loadMap = vi.hoisted(() => vi.fn())
vi.mock('@amap/amap-jsapi-loader', () => ({ default: { load: loadMap } }))

function fixture(): TripPlanResponse {
  const stops = ['故宫', '景山', '西安城墙'].map((name, i) => ({
    name, description: '', address: '', visit_duration: 90, ticket_price: 20,
    location: { longitude: 116 + i, latitude: 39 },
    estimated_arrival: '09:00', estimated_departure: '10:30', travel_minutes: i ? 20 : null,
    reservation_required: !i, reservation_tips: !i ? '提前七天预约' : '',
    opening_hours: { provider: 'amap' as const, status: 'available' as const,
      weekly_text: '周一闭馆', today_text: '', fetched_at: '' },
  }))
  return {
    success: true, message: 'ok', plan_id: 'p', revision: 3,
    data: {
      city: '北京', cities: ['北京', '西安'], start_date: '2026-06-01', end_date: '2026-06-02',
      overall_suggestions: '注意防晒', weather_info: [],
      days: ['北京', '西安'].map((city, i) => ({
        day_index: i, city, date: '2026-06-0' + (i + 1), description: '', transportation: '地铁',
        accommodation: '旅行酒店', meals: [{ type: 'lunch', name: '面馆' }],
        attractions: i ? stops.slice(2) : stops.slice(0, 2),
        warnings: i ? [] : [{ code: 'closed', severity: 'warning', message: '当天可能闭馆', attraction_index: 0 }],
      })),
      budget: { total: 660, total_attractions: 60, total_hotels: 300, total_meals: 100,
        total_transportation: 100, total_inter_city_transport: 100 },
    },
    graph_data: {
      nodes: stops.map(({ name }, i) => ({
        id: String(i), name, day_index: i === 2 ? 1 : 0, attraction_index: i % 2,
        category: 0, node_type: 'attraction', symbolSize: 25,
      })),
      edges: [{ source: '0', target: '1', edge_type: 'route', travel_minutes: 20 }],
      categories: [{ name: '景点' }],
    },
  }
}

function proposal(): CopilotResponse {
  const plan = fixture().data!
  plan.days[0].attractions[1].locked = true
  return {
    success: true, reply: '请确认改动', proposed_plan: plan,
    proposed_graph: { nodes: [{ id: 'locked', name: '景山', category: 0, symbolSize: 25 }], edges: [], categories: [] },
    diff: {
      summary: '建议调整 1 天行程，共 1 项改动',
      changes: [{ day_index: 0, action: 'lock_attraction', description: '景山', before: '未锁定', after: '已锁定' }],
      budget_before: 660, budget_after: 660, budget_delta: 0, distance_before_km: 3, distance_after_km: 3,
    },
    rejected_actions: [],
  }
}

let unmount: (() => void) | undefined
afterEach(() => {
  unmount?.()
  unmount = undefined
  vi.restoreAllMocks()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

async function setup(preload = true, key = '', response = fixture()) {
  vi.spyOn(api, 'getRuntimeMapJsKey').mockReturnValue(key)
  vi.spyOn(api, 'listPlanRevisions').mockResolvedValue([
    { plan_id: 'p', revision: 1, change_summary: '初始版本', created_at: '2026-05-10' },
  ])
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/result', name: 'Result', component: TripWorkbenchView },
  ] })
  await router.push('/result?plan_id=p')
  const root = new TestElement('root')
  const pinia = createPinia()
  const app = renderer.createApp(TripWorkbenchView).use(pinia).use(router)
  const trip = useTripStore(pinia)
  if (preload) trip.setTripResponse(response)
  app.mount(root)
  unmount = () => app.unmount()
  await nextTick()
  return { trip, root, router }
}

function hotel(name: string, longitude: number) {
  return { name, address: '东城区', location: { longitude, latitude: 39 }, price_range: '', rating: '', distance: '', type: '' }
}

function mockRoutes() {
  const lines: object[] = []
  const pins = new Map<string, () => void>()
  const setFitView = vi.fn()
  const panTo = vi.fn()
  const popup = vi.fn()
  const windows: string[] = []
  class Element {
    style = {}
    textContent = ''
    append(...nodes: (Element | string)[]) {
      this.textContent += nodes.map(n => typeof n === 'string' ? n : n.textContent).join('')
    }
  }
  vi.stubGlobal('document', { createElement: () => new Element() })
  loadMap.mockResolvedValue({
    Map: class {
      panTo = panTo
      clearMap() { lines.length = 0; pins.clear() }
      add = vi.fn()
      destroy = vi.fn()
      setFitView = setFitView
    },
    Marker: class {
      label: string
      constructor({ content }: { content: Element }) { this.label = content.textContent }
      on(_: string, click: () => void) { pins.set(this.label, click) }
    },
    Pixel: class {},
    Polyline: class { constructor(options: object) { lines.push(options) } },
    InfoWindow: class {
      constructor({ content }: { content: Element }) { windows.push(content.textContent) }
      open = popup
      close = vi.fn()
    },
  })
  return { lines, pins, setFitView, panTo, popup, windows }
}

describe('trip workbench', () => {
  it('relocates from the warning dialog, preserves XHS and redraws both route views with undo', async () => {
    const response = fixture()
    const day = response.data!.days[0]
    const post = { kind: 'xhs' as const, title: '冬季喀纳斯', url: 'https://xhslink.com/abc', fetched_at: '' }
    day.city = '新疆'
    day.zone = '喀纳斯'
    Object.assign(day.attractions[0], { name: '神仙湾', location: { longitude: 77.8476, latitude: 35.5676 }, sources: [post] })
    day.warnings = [{ code: 'location_outlier', message: '偏离片区', severity: 'warning', attraction_index: 0 }]
    const hit = { id: 'kanas', name: '喀纳斯神仙湾', type: '景区', address: '布尔津县',
      location: { longitude: 87.12, latitude: 48.69 } }
    const search = vi.spyOn(api.default, 'get').mockResolvedValue({ data: { data: [hit] } })
    const { lines, panTo } = mockRoutes()
    const { root, trip } = await setup(true, 'test-key', response)
    await vi.dynamicImportSettled()
    const correct = root.button('一键纠偏定位')
    ;(correct.props.onClick as (event: Event) => void)(new Event('click'))
    await nextTick()
    const dialog = root.find('dialog', el => el.props['aria-label'] === '编辑/纠偏景点')
    const searchForm = dialog.find('form', el => el.content.includes('搜索'))
    await (searchForm.props.onSubmit as (event: Event) => Promise<void>)(new Event('submit'))
    await nextTick()
    expect(search).toHaveBeenCalledWith('/api/poi/search', expect.objectContaining({
      params: { keywords: '喀纳斯 神仙湾', city: '新疆', citylimit: false, limit: 8 },
    }))
    await dialog.find('button', el => el.content.includes(hit.name)).click()
    const edit = dialog.find('form', el => el.props.id === 'poi-edit')
    ;(edit.props.onSubmit as (event: Event) => void)(new Event('submit'))
    await nextTick()
    expect(trip.currentDay?.attractions[0]).toMatchObject({ location: hit.location, address: hit.address,
      name: hit.name, poi_id: hit.id, sources: [post, expect.objectContaining({ kind: 'amap' })] })
    expect(trip.currentDay?.warnings).toEqual([])
    expect(trip.currentDay?.schedule_stale).toBe(true)
    expect(trip.graphData?.nodes[0]).toMatchObject({ name: hit.name, location: hit.location, sources_count: 2 })
    expect(panTo).toHaveBeenLastCalledWith([87.12, 48.69])
    expect(lines[0]).toMatchObject({ path: [[87.12, 48.69], [117, 39]] })
    await root.button('全程路线').click()
    await root.button('撤销').click()
    expect(lines[0]).toMatchObject({ path: [[77.8476, 35.5676], [117, 39]] })
    expect(trip.graphData).toEqual(response.graph_data)
    await root.button('重做').click()
    expect(lines[0]).toMatchObject({ path: [[87.12, 48.69], [117, 39]] })
    expect(trip.isDirty).toBe(true)
  })

  it('adds a stop, changes the overnight anchor and meals, and restores each draft and graph', async () => {
    const response = fixture()
    const [first, second] = response.data!.days
    first.hotel = { ...hotel('旧酒店', 115), estimated_cost: 300 }
    first.meals[0].estimated_cost = 100
    first.overnight_zone = '东城'
    second.city = first.city
    const { lines, pins } = mockRoutes()
    const { root, trip } = await setup(true, 'test-key', response)
    await vi.dynamicImportSettled()
    await root.button('全程路线').click()
    editDay(trip, { type: 'add-stop', stop: { ...first.attractions[0], name: '新景点',
      location: { longitude: 116.5, latitude: 39 }, ticket_price: 25.55 } })
    await nextTick()
    expect(trip.selectedAttractionKey).toBe('0:2')
    expect(pins.has('D1·3')).toBe(true)
    const added = trip.graphData!.nodes.find(n => n.name === '新景点')!
    expect(added.attraction_index).toBe(2)
    expect(trip.graphData!.edges).toContainEqual(expect.objectContaining({ source: '1', target: added.id, edge_type: 'route' }))
    expect(trip.draftPlan?.budget).toMatchObject({ total: 685.55, total_attractions: 85.55 })
    editDay(trip, { type: 'update-hotel', hotel: { ...hotel('新酒店', 114), estimated_cost: 240.25 }, accommodation: '东城' })
    await nextTick()
    expect(lines).toMatchObject([{ path: [[114, 39], [116, 39], [117, 39], [116.5, 39], [114, 39]] },
      { path: [[114, 39], [118, 39]] }])
    expect(trip.graphData!.nodes.some(n => n.name === '新酒店')).toBe(true)
    expect(trip.draftPlan?.budget).toMatchObject({ total_hotels: 240.25, total: 625.8 })
    editDay(trip, { type: 'add-meal', meal: { type: 'snack', name: '酸奶', estimated_cost: 10.1 } })
    editDay(trip, { type: 'update-meal', index: 1, meal: { type: 'snack', name: '奶茶', estimated_cost: 12.2 } })
    expect(trip.draftPlan?.budget).toMatchObject({ total_meals: 112.2, total: 638 })
    expect(trip.graphData!.nodes.some(n => n.name.includes('奶茶'))).toBe(true)
    editDay(trip, { type: 'delete-meal', index: 1 })
    expect(trip.currentDay?.meals).toEqual(first.meals)
    expect(trip.draftPlan?.budget).toMatchObject({ total_meals: 100, total: 625.8 })
    editDay(trip, { type: 'update-hotel', hotel: null, accommodation: '东城附近', accommodation_cost: 200 })
    await nextTick()
    expect(trip.currentDay?.hotel).toBeNull()
    expect(trip.draftPlan?.budget).toMatchObject({ total_hotels: 200, total: 585.55 })
    expect(pins.has('D2·起')).toBe(false)
    const finalGraph = trip.graphData
    for (let i = 0; i < 6; i++) trip.undo()
    await nextTick()
    expect(trip.draftPlan).toEqual(response.data)
    expect(trip.graphData).toEqual(response.graph_data)
    expect(pins.has('D1·3')).toBe(false)
    for (let i = 0; i < 6; i++) trip.redo()
    await nextTick()
    expect(trip.graphData).toEqual(finalGraph)
    expect(trip.draftPlan?.budget?.total).toBe(585.55)
    expect(pins.has('D1·3')).toBe(true)
  })

  it('keeps the other outlier attached after reorder and manual coordinate correction', async () => {
    const response = fixture()
    const [day] = response.data!.days
    day.warnings = day.attractions.map((stop, i) => ({
      code: 'location_outlier', severity: 'warning', attraction_index: i, message: stop.name,
    }))
    const { trip } = await setup(true, '', response)
    editDay(trip, { type: 'move', index: 0, to: 1 })
    editDay(trip, { type: 'update-stop', index: 1, patch: {
      location: { longitude: 116.4, latitude: 39.9 }, ticket_price: 19.99, description: '从午门进入',
    } })
    expect(trip.currentDay?.warnings).toMatchObject([{ message: '景山', attraction_index: 0 }])
    expect(trip.draftPlan?.budget).toMatchObject({ total: 659.99, total_attractions: 59.99 })
    expect(trip.graphData?.nodes.find(n => n.id === '0')?.value).toContain('从午门进入')
    expect(trip.graphData?.nodes.filter(n => n.node_type === 'risk')).toMatchObject([{ name: '景山', attraction_index: 0 }])
    trip.undo()
    expect(trip.currentDay?.warnings).toHaveLength(2)
    trip.redo()
    expect(trip.currentDay?.warnings).toHaveLength(1)
  })

  it('allows the first stop on an empty transfer day and rejects invalid coordinates', async () => {
    const response = fixture()
    const day = response.data!.days[0]
    const stop = day.attractions[0]
    Object.assign(day, { day_type: 'transfer', attractions: [], warnings: [] })
    delete response.graph_data
    const { root, trip } = await setup(true, '', response)
    await root.button('+ 添加景点').click()
    await root.button('取消').click()
    editDay(trip, { type: 'add-stop', stop: { ...stop, location: { longitude: 71, latitude: 39 } } })
    expect(trip.canUndo).toBe(false)
    editDay(trip, { type: 'add-stop', stop })
    await nextTick()
    expect(trip.currentDay?.attractions).toHaveLength(1)
    expect(trip.selectedAttractionKey).toBe('0:0')
    expect(trip.graphData?.nodes.some(n => n.name === stop.name)).toBe(true)
    expect(root.content).toContain('116.00000, 39.00000')
  })

  it('keeps regional endpoints and saves an empty transfer day', async () => {
    const response = fixture()
    const plan = response.data!
    plan.route_mode = 'regional_loop'
    plan.scope = 'province'
    plan.days[0].hotel = hotel('出发酒店', 115)
    Object.assign(plan.days[1], { day_type: 'transfer', zone: '博州', overnight_zone: '博乐',
      end_anchor: '博乐车站', transfer_info: '跨区自驾' })
    const save = vi.spyOn(api, 'saveTripPlan').mockImplementation(async (_, data) => ({ ...response, data, revision: 4 }))
    const { trip, root } = await setup(true, '', response)
    trip.selectAttraction(1, 0)
    editDay(trip, { type: 'delete', index: 0 })
    await nextTick()
    expect(trip.selectedAttractionKey).toBeNull()
    expect(root.content).toContain('转场日')
    expect(root.content).toContain('0 个景点')
    expect(root.content).toContain('出发酒店')
    expect(root.content).toContain('博乐车站')
    expect(resolveDayEndpoints(plan, 1).endAnchor).toMatchObject({ label: '博乐车站', position: null })
    expect(root.content).toContain('夜宿 博乐')
    expect(root.content).not.toContain('单日 AI 重规划')
    await trip.saveDraft()
    expect(save.mock.calls[0][1].days[1]).toMatchObject({ attractions: [], day_type: 'transfer', zone: '博州' })
    expect(trip.draftPlan?.route_mode).toBe('regional_loop')
    expect(trip.revision).toBe(4)
  })

  it('exports dates, stops, timing, reservations, warnings, stay, meals and budget', () => {
    const text = formatTripAsMarkdown(fixture().data!)
    for (const value of ['北京 → 西安', '2026-06-01', '2026-06-02', '故宫', '西安城墙', '09:00 - 10:30',
      '周一闭馆', '需预约', '提前七天预约', '当天可能闭馆', '旅行酒店', '面馆', '总预算 ¥660', '城际交通 ¥100']) {
      expect(text).toContain(value)
    }
  })

  it('switches days, selects warning index zero, locks and reorders with undo and redo', async () => {
    const { root, trip } = await setup()
    expect(root.content).toContain('北京 → 西安')
    expect(root.content).toContain('路程 20 分钟')
    await root.find('button', el => el.content.includes('Day 2')).click()
    expect(trip.selectedDayIndex).toBe(1)
    expect(root.button('删除').props.disabled).toBe(true)
    await root.find('button', el => el.content.includes('Day 1')).click()
    await root.button('当天可能闭馆').click()
    expect(trip.selectedAttractionKey).toBe('0:0')
    await root.button('锁定').click()
    expect(trip.currentDay?.attractions[0].locked).toBe(true)
    await root.button('下移').click()
    expect(trip.currentDay?.attractions[1].name).toBe('故宫')
    expect(trip.graphData?.nodes[0].attraction_index).toBe(1)
    expect(trip.graphData?.edges[0]).toMatchObject({ source: '1', target: '0', travel_minutes: null })
    await root.button('撤销').click()
    expect(trip.currentDay?.attractions[0].name).toBe('故宫')
    await root.button('重做').click()
    const moved = root.find('article', el => el.content.includes('故宫'))
    await moved.button('上移').click()
    expect(trip.currentDay?.attractions[0].name).toBe('故宫')
    editDay(trip, { type: 'price', index: 0, value: 50 })
    expect(trip.currentDay?.attractions[0].ticket_price_source).toBe('manual')
    expect(trip.draftPlan?.budget?.total).toBe(690)
    expect(trip.savedResponse?.data?.budget?.total).toBe(660)
  })

  it('synchronizes timeline, coordinate list and chart selections in both directions', async () => {
    const { trip, root } = await setup()
    await root.find('article', el => el.content.includes('景山')).click()
    const marker = () => root.find('button', el => el.content.includes('117.00000'))
    expect(marker().props['aria-pressed']).toBe(true)
    await root.find('button', el => el.content.includes('116.00000')).click()
    expect(trip.selectedAttractionKey).toBe('0:0')
    await root.button('行程语义图谱').click()
    await vi.dynamicImportSettled()
    expect(chart.dispatchAction).toHaveBeenCalledWith({ type: 'highlight', seriesIndex: 0, dataIndex: 0 })
    await root.find('article', el => el.content.includes('景山')).click()
    expect(chart.dispatchAction).toHaveBeenCalledWith({ type: 'showTip', seriesIndex: 0, dataIndex: 1 })
    chart.on.mock.calls[0][1]({ dataType: 'node', dataIndex: 2 })
    await nextTick()
    expect(trip.selectedAttractionKey).toBe('1:0')
    expect(root.find('article', el => el.props['aria-current'] === 'step').content).toContain('西安城墙')
    await root.button('高德地图').click()
    expect(root.find('button', el => el.content.includes('118.00000')).props['aria-pressed']).toBe(true)
  })

  it('pans and opens a popup for timeline selections and follows AMap marker clicks', async () => {
    const { panTo, popup, pins } = mockRoutes()
    const { root, trip } = await setup(true, 'test-key')
    await vi.dynamicImportSettled()
    expect(loadMap).toHaveBeenCalledWith({ key: 'test-key', version: '2.0' })
    await root.find('article', el => el.content.includes('景山')).click()
    expect(panTo).toHaveBeenCalledWith([117, 39])
    expect(popup).toHaveBeenCalledWith(expect.anything(), [117, 39])
    pins.get('起·1')!()
    await nextTick()
    expect(trip.selectedAttractionKey).toBe('0:0')
    expect(root.find('article', el => el.props['aria-current'] === 'step').content).toContain('故宫')
  })

  it('joins colored daily paths across cities and opens a day from the legend', async () => {
    const { lines, pins } = mockRoutes()
    const response = fixture()
    const [first, second] = response.data!.days
    first.attractions.push({ ...first.attractions[0], name: '待核实', location: { longitude: 0, latitude: 0 } })
    second.hotel = hotel('城墙酒店', 119)
    const { root, trip } = await setup(true, 'test-key', response)
    await vi.dynamicImportSettled()
    await root.button('全程路线').click()
    expect(lines).toEqual([
      expect.objectContaining({ strokeColor: '#0d9488', strokeStyle: 'solid', showDir: true,
        strokeWeight: 5, strokeOpacity: 0.88, path: [[116, 39], [117, 39]] }),
      expect.objectContaining({ strokeColor: '#64748b', strokeStyle: 'dashed', strokeWeight: 3,
        strokeOpacity: 0.65, path: [[117, 39], [119, 39]] }),
      expect.objectContaining({ strokeColor: '#4f46e5', showDir: true, path: [[119, 39], [118, 39], [119, 39]] }),
    ])
    expect([...pins.keys()]).toEqual(['D1·1', 'D1·2', 'D2·1', 'D2·起/终'])
    const legend = root.find('nav', el => el.props['aria-label'] === '全程路线图例')
    expect(legend.content).toContain('跨日衔接')
    await legend.find('button', el => el.content.includes('西安')).click()
    expect(trip.selectedDayIndex).toBe(1)
    expect(trip.selectedAttractionKey).toBeNull()
    expect(root.button('当天路线').props['aria-pressed']).toBe(true)
  })

  it('fits the hotel loop, toggles both dashed legs, and shows timeline endpoints', async () => {
    const { lines, pins, setFitView, windows } = mockRoutes()
    const response = fixture()
    const first = response.data!.days[0]
    first.hotel = hotel('故宫酒店', 115)
    first.start_time = '08:15'
    const { root } = await setup(true, 'test-key', response)
    await vi.dynamicImportSettled()
    expect(lines).toEqual([
      expect.objectContaining({ strokeStyle: 'dashed', strokeColor: '#10b981', showDir: true, path: [[115, 39], [116, 39]] }),
      expect.objectContaining({ strokeStyle: 'solid', strokeColor: '#0d9488', path: [[116, 39], [117, 39]] }),
      expect.objectContaining({ strokeStyle: 'dashed', strokeColor: '#6366f1', showDir: true, path: [[117, 39], [115, 39]] }),
    ])
    expect(setFitView.mock.calls[0][0]).toHaveLength(3)
    pins.get('起/终')!()
    expect(windows[0]).toContain('当日起点 · 故宫酒店 (08:15 出发)')
    const start = root.find('li', el => el.props['aria-label'] === '当日起点')
    expect(start.content).toContain('08:15 出发')
    expect(start.content).toContain('故宫酒店')
    expect(root.find('li', el => el.props['aria-label'] === '当日终点').content).toContain('返程入住')
    expect(root.find('ol', el => el.props['aria-label'] === '当日路线').content).toContain('终点：')
    await root.button('含酒店起终点').click()
    expect([...pins.keys()]).toEqual(['起·1', '终·2'])
    expect(lines).toHaveLength(1)
  })

  it('starts at the previous hotel only in the same city and ignores invalid hotel coordinates', async () => {
    const { pins, lines } = mockRoutes()
    const response = fixture()
    const plan = response.data!
    const [first, second] = plan.days
    first.hotel = hotel('老城酒店', 115)
    second.hotel = hotel('新城酒店', 0)
    expect(resolveDayEndpoints(plan, 1).startAnchor).toMatchObject({ kind: 'stop', label: '西安城墙' })
    second.hotel = hotel('新城酒店', 119)
    expect(resolveDayEndpoints(plan, 1).startAnchor?.label).toBe('新城酒店')
    second.city = first.city
    const { trip } = await setup(true, 'test-key', response)
    await vi.dynamicImportSettled()
    trip.selectAttraction(1, null)
    await nextTick()
    expect([...pins.keys()]).toEqual(['1', '起', '终'])
    expect(lines).toMatchObject([{ path: [[115, 39], [118, 39]] }, { path: [[118, 39], [119, 39]] }])
  })

  it('splits long paragraphs and list markers into deduplicated suggestion cards', async () => {
    const dense = '提前预约博物馆，携带身份证并按时段入场。早高峰可选择地铁，减少在路上等待的时间；酒店尽量选在商圈附近，晚上找餐厅会更方便。早晚温差较大，记得准备一件轻便外套和舒适的鞋。保管好随身物品，贵重物品尽量随身携带。'
    const tips = parseTravelSuggestions(dense)
    expect(tips.map(t => t.category)).toEqual(['booking', 'transport', 'dining_stay', 'weather_gear', 'tips'])
    expect(parseTravelSuggestions(' 1. 预约  2. 地铁\n1、酒店\n①雨伞 ②拍照\n- 拍照\n• 步行 1.5 公里 ')
      .map(t => t.text)).toEqual(['预约', '地铁', '酒店', '雨伞', '拍照', '步行 1.5 公里'])
    const response = fixture()
    response.data!.overall_suggestions = dense
    const { root } = await setup(true, '', response)
    await root.button('预算与天气').click()
    await vi.dynamicImportSettled()
    for (const tip of tips) {
      expect(root.find('li', el => el.content.includes(tip.label)).content).toContain(tip.text)
    }
  })

  it('highlights matching remark stops and counts matches across days', async () => {
    expect(extractFocusTerms('喀纳斯是重点，想深度玩两天')).toEqual(['喀纳斯'])
    expect(extractFocusTerms('禾木、禾木和早茶，想去迪士尼，博物馆，兵马俑')).toEqual(['禾木', '早茶', '迪士尼', '博物馆'])
    expect(extractFocusTerms('不去迪士尼')).toEqual([])
    expect(matchesFocusTerms('Kanas Lake', ['kanas'])).toBe(true)
    expect(matchesFocusTerms('天坛', [])).toBe(false)
    const response = fixture()
    response.data!.focus_notes = '故宫是重点，想去西安城墙'
    response.data!.collection_notices = ['北京：小红书登录已过期，已使用本地知识库。']
    const { root } = await setup(true, '', response)
    expect(root.content).toContain('核心备注重点')
    expect(root.content).toContain(response.data!.focus_notes)
    expect(root.content).toContain('全程匹配 2 个景点')
    expect(root.content).toContain('已使用本地知识库')
    const card = (i: number) => root.find('article', el => el.props['data-stop'] === i)
    expect(card(0).content).toContain('★ 备注重点')
    expect(card(1).content).not.toContain('★ 备注重点')
  })

  it('shows source titles in cards and popups, and deduplicates the day summary with safe links', async () => {
    const { pins, windows } = mockRoutes()
    const response = fixture()
    const [first, second] = response.data!.days[0].attractions
    const post = { kind: 'xhs' as const, title: '《北京三天两晚攻略》', url: 'https://www.xiaohongshu.com/explore/abc', fetched_at: '2026-06-01T12:00:00' }
    first.sources = [post, { ...post, kind: 'amap', title: '开放时间核验', url: 'https://www.amap.com/detail/1' }]
    second.sources = [post, { ...post, kind: 'note', title: '本地笔记', url: 'javascript:alert(1)' }]
    const { root } = await setup(true, 'test-key', response)
    await vi.dynamicImportSettled()
    const card = root.find('article', el => el.props['data-stop'] === 0)
    for (const value of ['推荐依据与出处', '小红书', post.title, '高德核验', '开放时间核验', '2026-06-01']) {
      expect(card.content).toContain(value)
    }
    const summary = root.find('details', el => el.content.includes('当日依据汇总'))
    expect(summary.content).toContain('1 篇小红书笔记 · 1 处高德核验 · 1 篇导入攻略')
    expect(summary.find('a', el => el.content.includes('查看原帖')).props.href).toBe(post.url)
    expect(() => summary.find('a', el => el.props.title === '本地笔记')).toThrow()
    pins.get('起·1')!()
    await nextTick()
    expect(windows[0]).toContain('09:00 - 10:30')
    expect(windows[0]).toContain('来源：小红书 · ' + post.title)
  })

  it('shows a supplied thumbnail only after loading and removes failed images', async () => {
    const response = fixture()
    const [first, second] = response.data!.days[0].attractions
    first.image_url = 'https://example.com/gugong.jpg'
    second.image_url = 'https://example.com/missing.jpg'
    const { root } = await setup(true, '', response)
    const photo = root.find('img', el => el.props.src === first.image_url)
    const missing = root.find('img', el => el.props.src === second.image_url)
    expect(photo.style.display).toBe('none')
    const load = photo.props.onLoad as () => void
    const fail = missing.props.onError as () => void
    load()
    fail()
    await nextTick()
    expect(photo.style.display).not.toBe('none')
    expect(missing.parent).toBeNull()
  })

  it('shares pending photo requests and caches an empty result on failure', async () => {
    const get = vi.spyOn(api.default, 'get').mockRejectedValueOnce(new Error('offline'))
    const pending = api.fetchAttractionPhoto('北海公园', '北京')
    expect(api.fetchAttractionPhoto(' 北海公园 ')).toBe(pending)
    await expect(pending).resolves.toBe('')
    await expect(api.fetchAttractionPhoto('北海公园')).resolves.toBe('')
    expect(get).toHaveBeenCalledTimes(1)
  })

  it('sends the draft to chat and only retries a missing route on the compatible endpoint', async () => {
    const payload = { message: '哪天最累？', trip_plan: fixture().data!, history: [] }
    const post = vi.spyOn(api.default, 'post')
      .mockRejectedValueOnce({ isAxiosError: true, response: { status: 404 } })
      .mockResolvedValueOnce({ data: { success: true, reply: '第一天' } })
    await expect(api.askTrip(payload)).resolves.toMatchObject({ reply: '第一天' })
    expect(post).toHaveBeenNthCalledWith(1, '/api/chat', payload, expect.anything())
    expect(post).toHaveBeenNthCalledWith(2, '/api/chat/ask', payload, expect.anything())
    post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 500 } })
    await expect(api.askTrip(payload)).rejects.toBeDefined()
    expect(post).toHaveBeenCalledTimes(3)
  })

  it.each([404, 405])('uses compatible chat only when copilot returns %i', async status => {
    const payload = { message: '哪天最累？', trip_plan: fixture().data!, history: [] }
    const signal = new AbortController().signal
    const post = vi.spyOn(api.default, 'post')
      .mockRejectedValueOnce({ isAxiosError: true, response: { status } })
      .mockResolvedValueOnce({ data: { success: true, reply: '第一天' } })
    await expect(api.askTripCopilot(payload, signal)).resolves.toMatchObject({ reply: '第一天' })
    expect(post).toHaveBeenNthCalledWith(1, '/api/chat/copilot', payload, { signal })
    expect(post).toHaveBeenNthCalledWith(2, '/api/chat', payload, { signal })
    post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 500 } })
    await expect(api.askTripCopilot(payload, signal)).rejects.toBeDefined()
    expect(post).toHaveBeenCalledTimes(3)
  })

  it('previews a copilot edit, applies the plan and graph together and undoes both', async () => {
    const { trip, root } = await setup()
    const response = proposal()
    const ask = vi.spyOn(api, 'askTripCopilot').mockResolvedValueOnce(response)
      .mockResolvedValueOnce({ success: true, reply: '已锁定景山', rejected_actions: [] })
    await root.button('AI 伴游').click()
    expect(root.content).toContain('寻迹 AI 伴游')
    const message = '帮我把第 1 天最后一个景点锁起来'
    await root.button(message).click()
    expect(ask.mock.calls[0][0]).toMatchObject({ message, trip_plan: fixture().data, history: [] })
    const card = root.find('section', el => el.props['aria-label'] === '改动预览')
    expect(card.content).toContain(response.diff!.summary)
    expect(card.content).toContain('未锁定')
    expect(card.content).toContain('已锁定')
    expect(card.content).not.toContain('预算变化')
    expect(card.content).not.toContain('路程变化')
    expect(trip.draftPlan).toEqual(fixture().data)
    expect(trip.canUndo).toBe(false)
    await card.button('应用到草稿').click()
    expect(root.content).toContain('已应用到草稿（可随时撤销或点击顶部保存）')
    expect(trip.draftPlan).toEqual(response.proposed_plan)
    expect(trip.graphData).toEqual(response.proposed_graph)
    expect(trip.savedResponse?.data).toEqual(fixture().data)
    expect(trip.canUndo).toBe(true)

    vi.stubGlobal('document', { activeElement: null })
    const input = root.find('input', el => el.props['aria-label'] === '向 AI 伴游提问')
    input.value = '哪些景点锁定了？'
    input.dispatchEvent(new Event('input'))
    await nextTick()
    const form = root.find('form', el => el.content.includes('发送'))
    await (form.props.onSubmit as (e: Event) => Promise<void>)(new Event('submit'))
    expect(ask.mock.calls[1][0].history).toEqual([
      { role: 'user', content: message }, { role: 'assistant', content: response.reply },
    ])
    await root.button('关闭').click()
    await root.button('撤销').click()
    expect(trip.draftPlan).toEqual(fixture().data)
    expect(trip.graphData).toEqual(fixture().graph_data)
    expect(trip.canUndo).toBe(false)
  })

  it('shows deltas and rejected actions, and invalidates a preview after a draft edit', async () => {
    const { trip, root } = await setup()
    const response = proposal()
    Object.assign(response.diff!, { budget_after: 640, budget_delta: -20, distance_after_km: 1.8 })
    response.rejected_actions.push('每天至少保留 1 个景点')
    vi.spyOn(api, 'askTripCopilot').mockResolvedValue(response)
    await root.button('AI 伴游').click()
    await root.button('帮我给第 1 天路线做防折返优化').click()
    expect(root.content).toContain('预算变化 -20 元')
    expect(root.content).toContain('路程变化 -1.2 公里')
    expect(root.content).toContain('每天至少保留 1 个景点')
    await root.button('关闭').click()
    await root.button('锁定').click()
    await root.button('AI 伴游').click()
    expect(root.content).toContain('草稿已变更')
    expect(root.content).not.toContain('应用到草稿')
    expect(trip.currentDay?.attractions[0].locked).toBe(true)
  })

  it('previews an older revision without mutating the saved version', async () => {
    const { root, trip } = await setup()
    const snapshot = fixture()
    snapshot.data!.days[0].attractions[0].name = '天坛'
    vi.spyOn(api, 'getPlanRevision').mockResolvedValue({ ...snapshot, revision: 1 })
    await root.button('历史版本').click()
    await root.button('预览此版本').click()
    expect(api.getPlanRevision).toHaveBeenCalledWith('p', 1)
    expect(trip.revision).toBe(3)
    expect(trip.isDirty).toBe(true)
    expect(root.content).toContain('天坛')
    await root.button('放弃修改').click()
    expect(trip.currentDay?.attractions[0].name).toBe('故宫')
  })

  it('keeps the draft on 409 until explicit reload', async () => {
    const { root, trip } = await setup()
    vi.spyOn(api.default, 'put').mockRejectedValue({ isAxiosError: true, response: { status: 409 } })
    vi.spyOn(api, 'resumeTripPlan').mockResolvedValue({ ...fixture(), revision: 4 })
    await root.button('锁定').click()
    await root.button('保存修改').click()
    expect(trip.isDirty).toBe(true)
    await root.button('重新加载最新行程').click()
    expect(trip.revision).toBe(4)
    expect(trip.isDirty).toBe(false)
  })

  it('uses the matching cache and loads a different query ID from the server', async () => {
    const storage = new Map<string, string>()
    vi.stubGlobal('sessionStorage', {
      getItem: (k: string) => storage.get(k), setItem: (k: string, v: string) => storage.set(k, v),
      removeItem: (k: string) => storage.delete(k),
    })
    cacheTrip(fixture(), 'p')
    const resume = vi.spyOn(api, 'resumeTripPlan').mockResolvedValue({ ...fixture(), plan_id: 'other' })
    const { trip, router } = await setup(false)
    expect(trip.planId).toBe('p')
    expect(resume).not.toHaveBeenCalled()
    await router.push('/result?plan_id=other')
    await vi.waitFor(() => expect(trip.planId).toBe('other'))
    expect(api.listPlanRevisions).toHaveBeenCalledWith('other')
    expect(cachedTrip('p')).toBeUndefined()
  })
})
