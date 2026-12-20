import { afterEach, expect, it, vi } from 'vitest'
import { createPinia } from 'pinia'
import { createRouter, createMemoryHistory } from 'vue-router'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import * as api from '@/services/api'
import type { TripPlan, RouteDecision } from '@/types'
import { comparisonTasks, trackComparison } from '@/platform/tripSession'
import PlanningSummary from '@/components/workbench/PlanningSummary.vue'
import ComparisonSnapshot from '@/components/workbench/ComparisonSnapshot.vue'
import PlannerHomeView from '../PlannerHomeView.vue'
import { renderer, TestElement } from './workbenchRenderer'

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const id = '1234'.repeat(8)
const metrics = {
  route_id: 'primary' as const, missing: ['鼓楼'], conflicts: 0, unknown: 1,
  unsourced: 0, peak_minutes: 310, distance_km: 12.34,
}

it('shows the historical priority order and distinguishes selection from recommendation', async () => {
  const html = await renderToString(createSSRApp(ComparisonSnapshot, { comparison: {
    compared_at: 1790000000, rule_version: 1, selected: 'alternative', recommended: 'primary',
    options: [{ ...metrics, route_id: 'alternative', peak_minutes: null }, metrics],
  } }))
  for (const text of ['系统推荐综合安排', '你选择了轻松优先', '鼓楼', '首项差异为最忙一天',
    '已知优先', '310 分钟', '待核实', '12.34 km', '无来源景点', '确认冲突', '规则 v1', '2026-'])
    expect(html).toContain(text)
  expect(html).not.toMatch(/>0 分钟|节省/)
})

it('does not manufacture a recommendation for an exact tie', async () => {
  const html = await renderToString(createSSRApp(ComparisonSnapshot, { comparison: {
    compared_at: 1790000000, rule_version: 1, selected: 'primary', recommended: null,
    options: [metrics, { ...metrics, route_id: 'alternative' }],
  } }))
  expect(html).toContain('两条路线指标持平')
  expect(html).not.toMatch(/系统推荐|首项差异/)
})

const primary = {
  route_id: 'primary' as const, title: '综合安排', peak_minutes: null, distance_km: 5, missing: ['鼓楼'],
  conflicts: 0, unknown: 1, stops: 1, sourced: 1, budget: null,
  days: [{ city: '西安', zone: '城内', overnight: '', stops: ['钟楼'], day_type: 'sightseeing' }],
}
const choice: RouteDecision = {
  options: [primary, { ...primary, route_id: 'alternative', title: '轻松优先', peak_minutes: 310, missing: [] }],
  recommended: 'alternative',
}

it('reopens a deferred comparison and recovers a committed choice after a network error', async () => {
  const storage = new Map<string, string>()
  vi.stubGlobal('document', { activeElement: null })
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => storage.get(key),
    setItem: (key: string, value: string) => storage.set(key, value),
  })
  const origin = api.getRuntimeApiBaseUrl()
  trackComparison(origin, id, true)
  expect(comparisonTasks('other')).toEqual([])
  vi.spyOn(api, 'getTripHistory').mockResolvedValue([])
  vi.spyOn(api, 'listKnowledgeCities').mockResolvedValue([])
  const resume = vi.spyOn(api, 'resumeTripPlan').mockResolvedValue({ success: true, plan_id: id, message: '', choice })
  const confirm = vi.spyOn(api, 'chooseTripRoute').mockRejectedValue(new Error('disconnected'))
  const data = { city: '西安', days: [{ attractions: [], meals: [] }] } as unknown as TripPlan
  vi.spyOn(api, 'pollTaskStatus').mockResolvedValue({
    status: 'completed', result: { success: true, plan_id: id, data, message: '完成' },
  })
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', name: 'Home', component: PlannerHomeView },
    { path: '/result', name: 'Result', component: { render: () => h('section') } },
    { path: '/knowledge', component: { render: () => h('section') } },
  ] })
  await router.push('/')
  const root = new TestElement('root')
  const app = renderer.createApp(PlannerHomeView).use(createPinia()).use(router)
  app.mount(root)
  try {
    const label = '继续比较 · ' + id.slice(0, 8)
    await root.button(label).click()
    expect(root.content).toContain('待核实')
    expect(root.content).toContain('310 分钟')
    expect(root.content).toContain('未覆盖重点 鼓楼')
    await root.button('稍后再选').click()
    expect([...storage.values()].join('')).not.toContain('鼓楼')
    await root.button(label).click()
    expect(resume).toHaveBeenCalledTimes(2)
    await root.button('选择轻松优先').click()
    await vi.waitFor(() => expect(router.currentRoute.value.query.plan_id).toBe(id))
    expect(confirm).toHaveBeenCalledExactlyOnceWith(id, 'alternative')
    expect(comparisonTasks(origin)).toEqual([])
  } finally { app.unmount() }
})

it('shows actual specialist timings and combined costs without inventing a token count', async () => {
  const html = await renderToString(createSSRApp(PlanningSummary, { report: {
    stage_ms: { collect: 110, draft: 130 }, elapsed_ms: 250, llm_calls: 2, tokens: 0,
    gap_queries: 2, gap_hits: 1, graph_hits: 4, review_attempts: 1, review_accepted: 1, verified_legs: 2,
  } }))
  expect(html).toContain('110 ms')
  expect(html).toContain('日程专家')
  expect(html).toContain('找到 1 项')
  expect(html).not.toContain('tokens')
})
