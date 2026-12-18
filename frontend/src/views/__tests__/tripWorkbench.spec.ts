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

async function setup(preload = true, key = '') {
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
  if (preload) trip.setTripResponse(fixture())
  app.mount(root)
  unmount = () => app.unmount()
  await nextTick()
  return { trip, root, router }
}

describe('trip workbench', () => {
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
    const panTo = vi.fn()
    const popup = vi.fn()
    const clicks: (() => void)[] = []
    vi.stubGlobal('document', { createElement: () => ({ style: {}, append: vi.fn() }) })
    loadMap.mockResolvedValue({
      Map: class {
        panTo = panTo
        clearMap = vi.fn()
        add = vi.fn()
        destroy = vi.fn()
        setFitView = vi.fn()
      },
      Marker: class { on(_: string, click: () => void) { clicks.push(click) } },
      Pixel: class {},
      Polyline: class {},
      InfoWindow: class { open = popup; close = vi.fn() },
    })
    const { root, trip } = await setup(true, 'test-key')
    await vi.dynamicImportSettled()
    expect(loadMap).toHaveBeenCalledWith({ key: 'test-key', version: '2.0' })
    await root.find('article', el => el.content.includes('景山')).click()
    expect(panTo).toHaveBeenCalledWith([117, 39])
    expect(popup).toHaveBeenCalledWith(expect.anything(), [117, 39])
    clicks[0]()
    await nextTick()
    expect(trip.selectedAttractionKey).toBe('0:0')
    expect(root.find('article', el => el.props['aria-current'] === 'step').content).toContain('故宫')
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
