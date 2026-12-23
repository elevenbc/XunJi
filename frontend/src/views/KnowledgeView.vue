<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, reactive, ref, watch } from 'vue'
import {
  BookOpen, CheckCircle2, CircleAlert, ClipboardPaste, Clock, ExternalLink, FileText, MapPin,
  MapPinned, Network, RefreshCw, Search, Trash2,
} from 'lucide-vue-next'
import PageIntro from '@/components/layout/PageIntro.vue'
import XhsSearchPanel from '@/components/knowledge/XhsSearchPanel.vue'
import { useKnowledgeStore } from '@/stores/knowledge'
import { retrieveKnowledge } from '@/services/api'
import { errorMessage } from '@/services/errors'
import type { KnowledgePoi } from '@/types'
import { sourceLink as link } from '@/utils/tripDetails'

defineEmits<{ 'open-settings': [] }>()
const manual = ref(false)
const CityGraph = defineAsyncComponent(() => import('@/components/knowledge/CityGraph.vue'))
const store = useKnowledgeStore()
const tabs = [['景点与避坑卡片', MapPinned], ['城市文旅知识图谱', Network], ['原始笔记记录', FileText]] as const
const tab = ref(0)
const guide = reactive({ city: '', title: '', url: '', content: '' })
const result = ref('')
const category = ref('')
const tag = ref('')
const pois = computed(() => store.cityDetail?.pois ?? [])
const categories = computed(() => [...new Set(pois.value.map(poi => poi.category).filter(Boolean))])
const tags = computed(() => [...new Set(pois.value.flatMap(poi => poi.tags))])
const query = ref('')
const retrieval = ref<Awaited<ReturnType<typeof retrieveKnowledge>>>()
const busy = ref(false)
const searchError = ref('')
let searchId = 0
const ranked = computed(() => {
  if (!retrieval.value) return pois.value
  const byName = new Map(pois.value.map(p => [p.name, p]))
  return retrieval.value.results.flatMap(name => byName.get(name) ?? [])
})
const filtered = computed(() => ranked.value.filter(poi =>
  (!category.value || poi.category === category.value) && (!tag.value || poi.tags.includes(tag.value))))
const sourceNames = { xhs: '小红书', amap: '高德地图', note: '导入笔记' }

const refresh = store.refreshCity

function clearSearch() {
  ++searchId
  retrieval.value = undefined
  busy.value = false
  searchError.value = ''
}

async function searchLocal() {
  if (!query.value.trim() || busy.value) return
  const id = ++searchId
  busy.value = true
  searchError.value = ''
  try {
    const data = await retrieveKnowledge(store.selectedCity, query.value.trim())
    if (searchId === id) {
      retrieval.value = data
      category.value = tag.value = ''
    }
  } catch (err) {
    if (searchId === id) searchError.value = errorMessage(err, '本地检索失败，请重试')
  } finally {
    if (searchId === id) busy.value = false
  }
}

async function submit() {
  result.value = ''
  try {
    const data = await store.importGuide({
      city: guide.city, content: guide.content, title: guide.title || undefined, url: guide.url || undefined,
    })
    result.value = `${data.city} · 新增 POI ${data.pois_saved} 个，新增顺路组合边 ${data.edges_saved} 条`
    guide.content = guide.title = guide.url = ''
    tab.value = 0
  } catch { /* The store exposes the server message and the form retains the guide. */ }
}

function remove(poi: KnowledgePoi) {
  if (confirm(`确定删除「${poi.name}」及其顺路组合？原始笔记将保留。`)) store.removePoi(poi.poi_key)
}

watch(query, clearSearch, { flush: 'sync' })
watch(pois, () => { category.value = tag.value = query.value = ''; clearSearch() })
onMounted(refresh)
</script>

<template>
  <PageIntro title="攻略知识库" subtitle="收藏旅行笔记，按城市整理景点、避坑提醒和顺路组合。" />
  <p v-if="store.error" class="warning mb-4 flex items-center justify-between gap-3" role="alert">
    {{ store.error }} <button class="shrink-0 underline" @click="refresh">刷新数据</button>
  </p>
  <div class="grid items-start gap-6 lg:grid-cols-[minmax(320px,2fr)_minmax(0,4fr)]">
    <aside class="grid min-w-0 gap-5">
      <section class="panel space-y-4">
        <div class="grid grid-cols-2 gap-1 rounded-xl bg-(--canvas) p-1" aria-label="攻略来源">
          <button class="chip justify-center border-transparent px-1 text-[13px]" :aria-pressed="!manual" @click="manual = false">
            <Search :size="15" />主动搜小红书
          </button>
          <button class="chip justify-center border-transparent px-1 text-[13px]" :aria-pressed="manual" @click="manual = true">
            <ClipboardPaste :size="15" />手动粘贴导入
          </button>
        </div>
        <XhsSearchPanel v-show="!manual" @open-settings="$emit('open-settings')" />
        <form v-show="manual" class="space-y-4" @submit.prevent="submit">
        <fieldset class="space-y-3" :disabled="store.importing">
          <label class="block">城市<input v-model.trim="guide.city" class="field mt-1" required placeholder="例如，西安" /></label>
          <label class="block">标题 <span class="muted text-xs">选填</span>
            <input v-model.trim="guide.title" class="field mt-1" placeholder="给这篇攻略起个名字" />
          </label>
          <label class="block">原文链接 <span class="muted text-xs">选填</span>
            <input v-model.trim="guide.url" class="field mt-1" type="url" pattern="https?://.+" placeholder="https://" />
          </label>
          <label class="block">攻略正文
            <textarea v-model.trim="guide.content" class="field mt-1" rows="5" required placeholder="粘贴小红书笔记或旅行攻略，自动提取景点、预约信息和避坑建议…" />
          </label>
          <button class="primary w-full" :disabled="!guide.city || !guide.content">{{ store.importing ? '正在提取景点…' : '导入并提取景点' }}</button>
        </fieldset>
        <p v-if="result" class="accent flex gap-2 rounded-lg bg-(--tint) p-3 text-[13px]" role="status">
          <CheckCircle2 class="shrink-0" :size="17" />{{ result }}
        </p>
        </form>
      </section>
      <section class="panel">
        <div class="mb-3 flex items-center justify-between">
          <h2 class="heading"><MapPin />已沉淀城市</h2>
          <button class="icon-btn" title="刷新城市" :disabled="store.loadingCities" @click="refresh"><RefreshCw :size="16" /></button>
        </div>
        <p v-if="!store.cities.length" class="muted text-[13px]">{{ store.loadingCities ? '加载中…' : '导入后，城市会出现在这里' }}</p>
        <div class="max-h-80 space-y-1 overflow-y-auto">
          <button v-for="item in store.cities" :key="item.city" :aria-pressed="item.city === store.selectedCity"
            class="block w-full rounded-lg p-3 text-left hover:bg-(--canvas) aria-pressed:bg-(--tint) aria-pressed:text-(--accent)"
            @click="store.selectCity(item.city)">
            <strong>{{ item.city }}</strong>
            <span class="muted mt-1 block text-xs">{{ item.poi_count }} 景点 · {{ item.note_count }} 笔记 · {{ item.edge_count }} 顺路组合</span>
          </button>
        </div>
      </section>
    </aside>
    <section class="panel min-h-96">
      <h2 class="heading mb-4"><BookOpen />{{ store.selectedCity || '城市详情' }}</h2>
      <div class="flex gap-5 overflow-auto border-b sm:gap-7">
        <button v-for="([label, icon], i) in tabs" :key="label" :aria-pressed="tab === i" @click="tab = i"
          class="muted flex shrink-0 items-center gap-2 border-b-2 border-transparent pb-3 text-[13px] font-medium aria-pressed:border-teal-600 aria-pressed:text-(--accent) sm:text-sm">
          <component :is="icon" class="hidden sm:inline" :size="16" />{{ label }}
        </button>
      </div>
      <div v-if="store.loadingDetail || !store.selectedCity" class="muted grid min-h-64 place-content-center justify-items-center gap-3 text-center">
        <Network class="accent mb-2" :size="44" :stroke-width="1.3" />
        <p>{{ store.loadingDetail || store.loadingCities ? '正在读取知识库…' : '导入攻略或选择城市，查看景点和路线' }}</p>
      </div>
      <template v-else-if="tab === 0">
        <form class="mt-4 flex items-center gap-2" @submit.prevent="searchLocal">
          <input v-model="query" type="search" class="field min-w-0 flex-1" maxlength="1000"
            aria-label="搜索本地景点" :placeholder="'在' + store.selectedCity + '找景点，例如「带孩子了解史前生物」'" />
          <button class="primary shrink-0" :disabled="busy || !query.trim()">
            <Search :size="15" />{{ busy ? '检索中…' : '搜本地' }}
          </button>
        </form>
        <p v-if="searchError" role="alert" class="warning mt-2">{{ searchError }}</p>
        <div v-if="retrieval" role="status" class="mt-3 space-y-1 text-[13px]">
          <p class="flex flex-wrap items-center gap-2">
            <span class="badge">{{ retrieval.mode === 'bm25+qwen' ? 'Qwen3 + BM25' :
              retrieval.mode === 'bm25+bge' ? 'BGE + BM25' : '关键词检索' }}</span>
            <span v-if="retrieval.fallback">向量服务暂不可用，已切换到关键词检索</span>
            <button class="accent ml-auto underline" @click="query = ''">查看全部</button>
          </p>
          <p v-if="retrieval.neighbors.length" class="muted">顺路备选（待核验车程） · {{ retrieval.neighbors.join('、') }}</p>
        </div>
        <div class="my-4 flex items-center gap-2">
          <select v-model="category" class="field max-w-36" aria-label="景点分类">
            <option value="">全部分类</option><option v-for="value in categories" :key="value">{{ value }}</option>
          </select>
          <select v-model="tag" class="field max-w-36" aria-label="景点标签">
            <option value="">全部标签</option><option v-for="value in tags" :key="value">{{ value }}</option>
          </select>
          <span class="muted ml-auto shrink-0 text-xs">{{ filtered.length }} 个景点</span>
        </div>
        <p v-if="!filtered.length" class="muted py-10 text-center">暂无符合条件的景点</p>
        <div class="grid gap-4 xl:grid-cols-2">
          <article v-for="poi in filtered" :key="poi.poi_key" class="min-w-0 space-y-3 rounded-xl border p-4 wrap-anywhere">
            <div class="flex items-center gap-2">
              <h3 class="text-base font-semibold">{{ poi.name }}</h3>
              <span v-if="poi.zone" class="badge">{{ poi.zone }}</span>
              <button class="icon-btn ml-auto hover:text-rose-600" :title="'删除' + poi.name" @click="remove(poi)"><Trash2 :size="16" /></button>
            </div>
            <p class="muted flex flex-wrap items-center gap-2 text-xs">
              {{ poi.category }} · 提及 {{ poi.mention_count }} 次
              <Clock :size="13" />{{ poi.recommended_duration }} 分钟
              <span v-if="poi.reservation_required" class="rounded-md bg-rose-500/10 px-2 py-1 danger">需预约</span>
            </p>
            <p v-if="poi.summary">{{ poi.summary }}</p>
            <p v-if="poi.reservation_tips" class="text-[13px] danger">{{ poi.reservation_tips }}</p>
            <div v-if="poi.pitfalls" class="warning flex gap-2"><CircleAlert class="mt-0.5 shrink-0" :size="15" />{{ poi.pitfalls }}</div>
            <div v-if="poi.tags.length" class="muted flex flex-wrap gap-2 text-xs">
              <button v-for="value in poi.tags" :key="value" class="hover:text-(--accent)" @click="tag = value">#{{ value }}</button>
            </div>
            <div class="flex flex-wrap gap-3 text-xs">
              <template v-for="(source, index) in poi.sources" :key="index">
                <a v-if="link(source.url, source.kind)" :href="link(source.url, source.kind)" :title="source.title" target="_blank" rel="noopener noreferrer"
                  class="accent inline-flex min-w-0 items-center gap-1 hover:underline">
                  <span class="badge shrink-0">{{ sourceNames[source.kind] }}</span>{{ source.title || '查看原文' }} <ExternalLink class="shrink-0" :size="12" />
                </a>
                <button v-else class="accent text-left" :title="source.title" @click="tab = 2">
                  <span class="badge">{{ sourceNames[source.kind] }}</span> {{ source.title || '查看笔记' }}
                </button>
              </template>
            </div>
          </article>
        </div>
      </template>
      <template v-else-if="tab === 1">
        <CityGraph v-if="store.cityGraph" :graph="store.cityGraph" />
        <p v-else class="muted py-10 text-center">暂无图谱数据</p>
      </template>
      <div v-else class="divide-y">
        <p v-if="!store.cityDetail?.notes.length" class="muted py-10 text-center">暂无笔记</p>
        <article v-for="note in store.cityDetail?.notes" :key="note.note_id" class="space-y-2 py-5 wrap-anywhere">
          <h3 class="font-semibold">{{ note.title || '未命名笔记' }}</h3>
          <p class="muted flex gap-3 text-xs">
            {{ note.fetched_at.slice(0,10) }}
            <a v-if="link(note.url)" :href="link(note.url)" target="_blank" rel="noopener noreferrer" class="accent">打开原文 ↗</a>
          </p>
          <p class="max-h-72 overflow-auto whitespace-pre-wrap">{{ note.raw_text }}</p>
        </article>
      </div>
    </section>
  </div>
</template>
