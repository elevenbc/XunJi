import { describe, it, expect, vi, afterEach } from 'vitest'
import { createSSRApp, h } from 'vue'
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

afterEach(() => vi.unstubAllGlobals())

describe('workbench rendering', () => {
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
    expect(html).toContain('国内 AI 旅行工作台')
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
