import { describe, it, expect, vi, afterEach } from 'vitest'
import { createSSRApp, h, nextTick } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia } from 'pinia'
import App from '@/App.vue'
import PlannerHomeView from '../PlannerHomeView.vue'
import KnowledgeView from '../KnowledgeView.vue'
import SettingsModal from '@/components/settings/SettingsModal.vue'
import { i18n } from '@/i18n'
import { useKnowledgeStore } from '@/stores/knowledge'
import { cacheTrip } from '@/platform/tripSession'
import * as api from '@/services/api'
import { renderer, TestElement } from './workbenchRenderer'

async function setup(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'Home', component: PlannerHomeView },
      { path: '/knowledge', name: 'Knowledge', component: KnowledgeView },
      { path: '/result', name: 'Result', component: { render: () => h('section', '行程内容') } },
    ],
  })
  const pinia = createPinia()
  const app = createSSRApp(App).use(pinia).use(router).use(i18n)
  await router.push(path)
  return { app, pinia }
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('workbench rendering', () => {
  it('previews XHS notes, omits unchecked and imported notes and refreshes the city graph', async () => {
    const city = '阿勒泰'
    const items = ['湖边攻略', '不需要的攻略', '旧攻略'].map((title, index) => ({
      note_id: String(index), title, text: title + '完整正文', excerpt: title + '摘要',
      url: index ? 'javascript:alert(1)' : 'https://www.xiaohongshu.com/explore/0',
      cover_url: '', author: '旅行者', likes: 18, fetched_at: '', already_imported: index === 2,
    }))
    const cities = vi.spyOn(api, 'listKnowledgeCities').mockResolvedValue([])
    const search = vi.spyOn(api, 'searchXhsKnowledgeNotes').mockResolvedValue({ city, success: true, keywords: '景点', items })
    const save = vi.spyOn(api, 'ingestSelectedXhsNotes').mockResolvedValue({
      success: true, city, notes_saved: 1, pois_saved: 2, edges_saved: 1, pois: [],
    })
    const detail = vi.spyOn(api, 'getKnowledgeCityDetail').mockResolvedValue({ city, pois: [], notes: [], edges: [] })
    const graph = vi.spyOn(api, 'getKnowledgeCityGraph').mockResolvedValue({
      city, nodes: [], edges: [], categories: [], stats: { city, node_count: 0, edge_count: 0,
        poi_count: 0, zone_count: 0, paired_edge_count: 0, nearby_edge_count: 0, top_hubs: [] },
    })
    const root = new TestElement('root')
    const openSettings = vi.fn()
    const app = renderer.createApp(KnowledgeView, { onOpenSettings: openSettings }).use(createPinia())
    app.mount(root)
    try {
      const form = root.find('form', el => el.content.includes('搜索候选笔记'))
      const input = form.find('input', el => el.props.required !== undefined)
      input.value = city
      input.dispatchEvent(new Event('input'))
      await nextTick()
      const submit = () => (form.props.onSubmit as (e: Event) => Promise<void>)(new Event('submit'))
      await submit()
      await nextTick()
      expect(search).toHaveBeenCalledWith({ city, keywords: '景点' })
      expect(save).not.toHaveBeenCalled()
      expect(root.content).toContain('湖边攻略摘要')
      expect(root.content).toContain('已入库')
      expect(root.find('a', el => el.content.includes('查看原帖')).props.href).toBe(items[0].url)
      expect(() => root.find('a', el => el.props.href === items[1].url)).toThrow()
      const checkbox = (id: string) => root.find('input', el => el.props.value === id)
      expect(checkbox('2').props.checked).toBe(false)
      expect(checkbox('1').props.checked).toBe(true)
      const change = checkbox('1').props.onChange as () => void
      change()
      await nextTick()
      await root.button('将选中的 1 篇提取入库').click()
      const { title, text, url, note_id, fetched_at } = items[0]
      expect(save).toHaveBeenCalledWith({ city, keywords: '景点', notes: [{ title, text, url, note_id, fetched_at }] })
      expect(cities).toHaveBeenCalledTimes(2)
      expect(detail).toHaveBeenCalledWith(city, { limit: 1000 })
      expect(graph).toHaveBeenCalledWith(city)
      expect(root.content).toContain('新增 POI 2 个，顺路组合边 1 条')
      search.mockRejectedValueOnce({ response: { status: 401, data: { detail: '登录已过期' } } })
      await submit()
      await nextTick()
      await root.button('打开设置更新 Cookie').click()
      expect(openSettings).toHaveBeenCalledOnce()
    } finally { app.unmount() }
  })

  it('shows a Chinese planner and links to the cached plan', async () => {
    const entries = new Map<string, string>()
    vi.stubGlobal('sessionStorage', {
      getItem: (key: string) => entries.get(key),
      setItem: (key: string, value: string) => entries.set(key, value),
      removeItem: (key: string) => entries.delete(key),
    })
    cacheTrip({ success: true, message: '', revision: 4, plan_id: 'abc' }, 'abc')
    const { app } = await setup('/')
    const html = await renderToString(app)
    expect(html).toContain('寻迹 XunJi')
    expect(html).toContain('生成可执行行程')
    expect(html).toContain('共 3 天')
    expect(html).toContain('/result?plan_id=abc')
    expect(entries.get('tripRevision:abc')).toBe('4')
  })

  it('renders POI details, withholds unsafe or mislabeled links and escapes guide text', async () => {
    const { app, pinia } = await setup('/knowledge')
    const store = useKnowledgeStore(pinia)
    store.selectedCity = '西安'
    store.cityDetail = {
      city: '西安', edges: [], notes: [],
      pois: [{
        city: '西安', poi_key: 'a', name: '西安城墙', category: '古迹', zone: '碑林区',
        address: '', longitude: null, latitude: null, recommended_duration: 60, mention_count: 2,
        tags: ['历史文化'], summary: '<script>alert(1)</script>', pitfalls: '注意闭园时间',
        updated_at: '', reservation_required: true, reservation_tips: '需预约',
        sources: [
          { kind: 'note', title: '', url: 'javascript:alert(1)', fetched_at: '' },
          { kind: 'amap', title: '', url: 'https://amap.com.invalid/', fetched_at: '' },
          { kind: 'xhs', title: '', url: 'https://www.xiaohongshu.com/explore/1', fetched_at: '' },
        ],
      }],
    }
    const html = await renderToString(app)
    expect(html).toContain('西安城墙')
    expect(html).toContain('注意闭园时间')
    expect(html).toContain('https://www.xiaohongshu.com/explore/1')
    expect(html).not.toMatch(/javascript:alert|<script>|amap.com.invalid/)
  })

  it('keeps the shared header on the full-width result route', async () => {
    const { app } = await setup('/result')
    const html = await renderToString(app)
    expect(html).toContain('<main class="w-full">')
    expect(html).toContain('行程内容')
    expect(html).toContain('<header')
  })

  it('can open settings before the backend responds', async () => {
    const html = await renderToString(createSSRApp(SettingsModal))
    expect(html).toContain('API Base URL')
    expect(html).toContain('个人旅行偏好记忆')
    expect(html).not.toContain('Google')
  })
})
