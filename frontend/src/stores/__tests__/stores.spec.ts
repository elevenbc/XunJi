import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useTripStore } from '../trip'
import { useKnowledgeStore } from '../knowledge'
import { useThemeStore } from '../theme'
import * as api from '@/services/api'
import type { CityKnowledgeGraphData, KnowledgePoi, TripPlanResponse } from '@/types'

vi.mock('@/services/api', () => ({
  optimizeTripRoute: vi.fn(), saveTripPlan: vi.fn(), listPlanRevisions: vi.fn(), getPlanRevision: vi.fn(),
  getKnowledgeCityDetail: vi.fn(), getKnowledgeCityGraph: vi.fn(), listKnowledgeCities: vi.fn(),
  importKnowledgeGuide: vi.fn(), deleteKnowledgePoi: vi.fn(),
}))

beforeEach(() => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
})
afterEach(() => vi.unstubAllGlobals())

function response(name = '故宫', revision = 2): TripPlanResponse {
  return {
    plan_id: 'plan', success: true, message: 'ok', revision,
    graph_data: { nodes: [], edges: [], categories: [] },
    data: {
      city: '北京', start_date: '2026-05-01', end_date: '2026-05-01',
      overall_suggestions: '', weather_info: [],
      days: [{
        day_index: 0, date: '2026-05-01', transportation: '步行', accommodation: '酒店',
        description: '一日游', meals: [], attractions: [{
          name, address: '', location: { latitude: 39, longitude: 116 }, description: '', visit_duration: 60,
        }],
      }],
    },
  }
}

describe('trip drafts', () => {
  it('keeps snapshots independent, supports undo/redo and drops redo on divergent edits', () => {
    const store = useTripStore()
    const original = response()
    store.setTripResponse(original)
    expect(store.planId).toBe('plan')
    expect(store.isDirty).toBe(false)
    expect(store.canUndo).toBe(false)
    store.mutateDraft(plan => { plan.days[0].attractions[0].name = '景山' })
    expect(store.isDirty).toBe(true)
    expect(store.savedResponse).toEqual(response())
    expect(original).toEqual(response())
    store.undo()
    expect(store.isDirty).toBe(false)
    expect(store.canRedo).toBe(true)
    expect(store.graphData).toEqual(original.graph_data)
    store.redo()
    expect(store.currentDay?.attractions[0].name).toBe('景山')
    store.undo()
    store.mutateDraft(plan => { plan.days[0].description = '新路线' })
    expect(store.canRedo).toBe(false)
    store.resetDraft()
    expect(store.draftPlan).toEqual(original.data)
    expect(store.canUndo || store.canRedo || store.isDirty).toBe(false)
  })

  it('keeps zero-based day and attraction selections, including index zero', () => {
    const store = useTripStore()
    store.setTripResponse(response())
    store.selectAttraction(0, 0)
    expect(store.selectedAttractionKey).toBe('0:0')
    expect(store.currentDay?.date).toBe('2026-05-01')
    store.selectAttraction(0, null)
    expect(store.selectedAttractionKey).toBeNull()
  })

  it('previews optimization without saving, then saves with the prior revision and refreshes versions', async () => {
    const store = useTripStore()
    store.setTripResponse(response())
    vi.mocked(api.optimizeTripRoute).mockResolvedValue(response('天坛'))
    await store.optimizeDraftRoute()
    expect(api.optimizeTripRoute).toHaveBeenCalledWith('plan', response().data, 2)
    expect(store.draftPlan).toEqual(response('天坛').data)
    expect(store.savedResponse).toEqual(response())
    expect(store.canUndo && store.isDirty).toBe(true)
    const versions = [{ revision: 3, change_summary: '更新', plan_id: 'plan', created_at: 'now' }]
    vi.mocked(api.listPlanRevisions).mockResolvedValue(versions)
    vi.mocked(api.saveTripPlan).mockResolvedValue(response('天坛', 3))
    await store.saveDraft()
    expect(api.saveTripPlan).toHaveBeenCalledWith('plan', response('天坛').data, 2)
    expect(store.savedResponse).toEqual(response('天坛', 3))
    expect(store.revision).toBe(3)
    expect(store.revisions).toEqual(versions)
    expect(store.isDirty || store.canUndo || store.saving).toBe(false)
  })

  it('previews old revisions without rolling back the server revision and keeps a rejected draft', async () => {
    const store = useTripStore()
    store.setTripResponse(response())
    vi.mocked(api.getPlanRevision).mockResolvedValue(response('什刹海', 1))
    await store.loadRevisionSnapshot(1)
    expect(store.revision).toBe(2)
    vi.mocked(api.saveTripPlan).mockRejectedValue(new Error('版本冲突'))
    await expect(store.saveDraft()).rejects.toThrow('版本冲突')
    expect(store.isDirty).toBe(true)
    expect(store.saving).toBe(false)
    expect(store.error).toBe('版本冲突')
  })
})

describe('knowledge', () => {
  const city = '北京'
  const summary = { city, poi_count: 1, note_count: 1, edge_count: 0, last_updated: '' }
  const poi: KnowledgePoi = {
    city, name: '故宫', poi_key: '北京:故宫', category: '人文', zone: '', address: '', longitude: null,
    latitude: null, recommended_duration: 60, summary: '', pitfalls: '', reservation_required: true,
    reservation_tips: '', tags: [], sources: [], mention_count: 1, updated_at: '',
  }
  const detail = { city, pois: [poi], edges: [], notes: [] }
  const graph: CityKnowledgeGraphData = {
    city, nodes: [], edges: [], categories: [],
    stats: { city, node_count: 0, poi_count: 0, zone_count: 0, edge_count: 0, paired_edge_count: 0, nearby_edge_count: 0, top_hubs: [] },
  }

  beforeEach(() => {
    vi.mocked(api.listKnowledgeCities).mockResolvedValue([summary])
    vi.mocked(api.getKnowledgeCityDetail).mockResolvedValue(detail)
    vi.mocked(api.getKnowledgeCityGraph).mockResolvedValue(graph)
  })

  it('fetches cities and selects filtered detail with the full graph', async () => {
    const store = useKnowledgeStore()
    await store.fetchCities()
    expect(store.cities).toEqual([summary])
    await store.selectCity(city, { category: '人文' })
    expect(api.getKnowledgeCityDetail).toHaveBeenCalledWith(city, { category: '人文' })
    expect(store.cityDetail).toEqual(detail)
    expect(store.cityGraph).toEqual(graph)
  })

  it('refreshes summaries, POIs and the graph after importing and deleting', async () => {
    const store = useKnowledgeStore()
    vi.mocked(api.importKnowledgeGuide).mockResolvedValue({
      city, success: true, notes_saved: 1, pois_saved: 1, edges_saved: 0, pois: [poi],
    })
    await store.importGuide({ city, content: '游览故宫' })
    expect(store.selectedCity).toBe(city)
    expect(store.cityDetail?.pois).toEqual([poi])
    expect(store.importing).toBe(false)
    vi.mocked(api.deleteKnowledgePoi).mockResolvedValue({ success: true, deleted: poi.poi_key })
    vi.mocked(api.listKnowledgeCities).mockResolvedValue([{ ...summary, poi_count: 0 }])
    vi.mocked(api.getKnowledgeCityDetail).mockResolvedValue({ ...detail, pois: [] })
    await store.removePoi(poi.poi_key)
    expect(api.deleteKnowledgePoi).toHaveBeenCalledWith(poi.poi_key)
    expect(store.cityDetail?.pois).toEqual([])
    expect(store.cities[0].poi_count).toBe(0)
    expect(api.getKnowledgeCityGraph).toHaveBeenCalledTimes(2)
  })

  it('ignores an older response after switching cities', async () => {
    const store = useKnowledgeStore()
    vi.mocked(api.getKnowledgeCityDetail).mockResolvedValueOnce({ ...detail, city: '西安' })
    await Promise.all([store.selectCity('西安'), store.selectCity(city)])
    expect(store.cityDetail?.city).toBe(city)
  })
})

describe('theme', () => {
  it('defaults to light and works without a browser', () => {
    const store = useThemeStore()
    expect(store.theme).toBe('light')
    store.toggleTheme()
    expect(store.theme).toBe('dark')
    store.toggleTheme()
    expect(store.theme).toBe('light')
  })

  it('restores and persists the preference', () => {
    const setItem = vi.fn()
    vi.stubGlobal('localStorage', { getItem: () => 'dark', setItem })
    const store = useThemeStore()
    expect(store.theme).toBe('dark')
    store.toggleTheme()
    expect(setItem).toHaveBeenCalledWith('travel_workbench_theme', 'light')
  })
})
