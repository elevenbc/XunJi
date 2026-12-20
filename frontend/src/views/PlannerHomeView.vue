<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  ArrowUpRight, BookOpen, Check, ChevronRight, CircleAlert, History, LoaderCircle,
  MapPinned, Plus, RefreshCw, Route, Sparkles,
} from 'lucide-vue-next'
import PageIntro from '@/components/layout/PageIntro.vue'
import TripForm from '@/components/planner/TripForm.vue'
import RouteComparison from '@/components/planner/RouteComparison.vue'
import { useTripStore } from '@/stores/trip'
import { useKnowledgeStore } from '@/stores/knowledge'
import { chooseTripRoute, generateTripPlan, resumeTripPlan, getRuntimeApiBaseUrl, pollTaskStatus, type GenerateTripPlanOptions } from '@/services/api'
import { errorMessage } from '@/services/errors'
import { cacheTrip, comparisonTasks, pendingForm, pendingTaskId, rememberTask, trackComparison } from '@/platform/tripSession'
import type { RouteDecision, RouteId, TripFormData, TripPlanResponse, TripTaskStage } from '@/types'

defineEmits<{ 'open-settings': [] }>()
const trip = useTripStore()
const knowledge = useKnowledgeStore()
const router = useRouter()
const steps = [
  ['检索专家', '分析需求与采集攻略'], ['路线专家', '核验车程与拆分路线'],
  ['检索专家', '查询住宿、餐饮与天气'], ['日程专家', '编排每日行程'],
  ['审核专家', '核验路线与开放时间'], ['主控', '生成和比较备选路线'], ['主控', '构建语义图谱'],
]
const stageStep: Record<TripTaskStage, number> = {
  submitted: 0, initializing: 0, intent_analysis: 0, attraction_search: 0,
  route_skeleton: 1, accommodation_search: 2, weather_search: 2, hotel_search: 2,
  planning: 3, plan_repair: 4, feasibility_check: 4, route_alternative: 5, route_compare: 5,
  route_choice: 5, graph_building: 6, completed: steps.length, failed: 0,
}
const step = computed(() => stageStep[trip.activeTask?.stage ?? 'submitted'] ?? 0)
const counts = computed(() => [
  [knowledge.cities.length, '城市'],
  [knowledge.cities.reduce((sum, item) => sum + item.poi_count, 0), '景点 POI'],
  [knowledge.cities.reduce((sum, item) => sum + item.edge_count, 0), '顺路组合'],
])
const failure = ref('')
const busyHistory = ref(false)
let controller: AbortController | undefined
let lastRequest = pendingForm()
let pending = pendingTaskId()
const choice = ref<RouteDecision>()
const saving = ref(false)
const comparisons = ref(comparisonTasks(getRuntimeApiBaseUrl()))
const comparing = ref(Boolean(lastRequest?.compare_routes || comparisons.value.includes(pending)))

function track(id: string, keep: boolean) {
  comparisons.value = trackComparison(getRuntimeApiBaseUrl(), id, keep)
}

function reopen(id: string) {
  pending = id
  lastRequest = undefined
  comparing.value = true
  rememberTask(id)
  generate()
}

async function finish(response: TripPlanResponse) {
  const id = response.plan_id || pending
  if (response.choice) {
    choice.value = response.choice
    track(pending, true)
    return
  }
  if (!response.data) throw new Error('未收到完整行程，请重新连接。')
  trip.setTripResponse({ ...response, plan_id: id })
  if (comparing.value) track(pending, false)
  rememberTask()
  cacheTrip({ ...response, plan_id: id }, id)
  await router.push({ name: 'Result', query: { plan_id: id } })
}

async function confirmRoute(route: RouteId) {
  if (saving.value || !pending) return
  saving.value = true
  failure.value = ''
  try {
    const result = await chooseTripRoute(pending, route)
    if (!controller?.signal.aborted) await finish(result)
  } catch (error) {
    // The confirmation may already have committed before the connection broke.
    const status = await pollTaskStatus(pending).catch(() => undefined)
    if (controller?.signal.aborted) return
    if (status?.status === 'completed' && status.result) await finish(status.result)
    else failure.value = errorMessage(error, '确认失败，请稍后重试')
  } finally { saving.value = false }
}

async function refreshHistory() {
  busyHistory.value = true
  await trip.loadHistory()
  busyHistory.value = false
}

async function generate(payload?: TripFormData) {
  if (payload) {
    lastRequest = payload
    comparing.value = !!payload.compare_routes
  }
  if (!pending && !lastRequest) return
  failure.value = ''
  trip.activeTask = { progress: 0, stage: 'submitted', message: pending ? '正在恢复任务…' : '正在提交行程…' }
  controller = new AbortController()
  const { signal } = controller
  const options: GenerateTripPlanOptions = {
    signal,
    onTaskCreated(task) {
      pending = task.task_id
      if (comparing.value) track(pending, true)
      rememberTask(pending, lastRequest)
    },
    onTaskEvent(event) {
      if (signal.aborted) return
      if (event.status === 'failed') {
        if (comparing.value) track(pending, false)
        pending = ''
        rememberTask()
      } else if (stageStep[event.stage] >= step.value && event.progress >= (trip.activeTask?.progress ?? 0)) {
        trip.activeTask = { stage: event.stage, progress: event.progress, message: event.message }
      }
    },
  }
  try {
    const response = pending
      ? await resumeTripPlan(pending, options)
      : await generateTripPlan(lastRequest!, options)
    if (signal.aborted) return
    await finish(response)
  } catch (e) {
    if (!signal.aborted) failure.value = errorMessage(e, '连接中断，请重试或检查后端地址')
  }
}

function dismiss() {
  choice.value = undefined
  failure.value = ''
  pending = ''
  rememberTask()
  trip.activeTask = null
}

onMounted(() => {
  refreshHistory()
  knowledge.fetchCities()
  if (pending) generate()
})
onUnmounted(() => {
  controller?.abort()
  trip.activeTask = null
})
</script>

<template>
  <PageIntro title="规划下一次旅行" subtitle="选好目的地和偏好，让 AI 安排每天的路线、交通与游览时间。" />
  <div class="grid items-start gap-5 lg:grid-cols-12 lg:gap-6">
    <div class="min-w-0 lg:col-span-7">
      <TripForm v-show="!trip.activeTask && !failure" @generate="generate" />
      <RouteComparison v-if="choice" :choice="choice" :saving="saving" :error="failure"
        @select="confirmRoute" @defer="dismiss" />
      <section v-else-if="trip.activeTask || failure" class="panel space-y-6" aria-live="polite">
        <h2 class="heading">
          <CircleAlert v-if="failure" class="!text-rose-500" /><Sparkles v-else />
          {{ failure ? '行程规划中断' : '正在生成行程' }}
          <span class="accent ml-auto tabular-nums">{{ trip.activeTask?.progress ?? 0 }}%</span>
        </h2>
        <div class="h-2 overflow-hidden rounded-full bg-(--line)">
          <div class="h-full rounded-full bg-teal-600 transition-[width]" :style="{ width: (trip.activeTask?.progress ?? 0) + '%' }" />
        </div>
        <ol>
          <li v-for="([role, name], i) in steps" v-show="i !== 5 || comparing" :key="name" class="relative flex gap-4 pb-7 last:pb-0"
            :class="i <= step ? 'accent' : 'muted'">
            <div v-if="i < steps.length - 1" class="absolute top-7 bottom-0 left-3.5 border-l" />
            <span class="grid size-7 place-items-center rounded-full border" :class="{ 'bg-(--tint)': i <= step }">
              <Check v-if="i < step" :size="16" />
              <LoaderCircle v-else-if="i === step && !failure" class="animate-spin" :size="16" />
              <template v-else>{{ i + (i === 6 && !comparing ? 0 : 1) }}</template>
            </span>
            <span class="pt-0.5 font-medium">{{ name }}</span>
            <span class="badge ml-auto self-start">{{ role }}</span>
          </li>
        </ol>
        <p class="rounded-lg bg-(--canvas) p-4" :class="{ danger: failure }">{{ failure || trip.activeTask?.message }}</p>
        <div v-if="failure" class="flex flex-wrap gap-3">
          <button v-if="/cookie|认证失败|小红书/i.test(failure)" class="secondary" @click="$emit('open-settings')">打开设置更新 Cookie</button>
          <button v-if="lastRequest || pending" class="primary" @click="generate()">重试</button>
          <button class="secondary" @click="dismiss">取消并返回</button>
        </div>
      </section>
    </div>
    <aside class="grid min-w-0 gap-5 lg:col-span-5 lg:gap-6">
      <section v-if="comparisons.length && !trip.activeTask" class="panel space-y-3">
        <h2 class="heading"><Route />待继续的路线比较</h2>
        <div v-for="id in comparisons" :key="id" class="flex items-center gap-2">
          <button class="secondary flex-1" @click="reopen(id)">继续比较 · {{ id.slice(0, 8) }}</button>
          <button class="muted text-xs" @click="track(id, false)">从本机移除</button>
        </div>
      </section>
      <section class="panel">
        <div class="mb-3 flex items-center justify-between">
          <h2 class="heading"><History />最近行程</h2>
          <button class="icon-btn" title="刷新最近行程" :disabled="busyHistory" @click="refreshHistory">
            <RefreshCw :size="15" :class="{ 'animate-spin': busyHistory }" />
          </button>
        </div>
        <div v-if="trip.history.length" class="max-h-80 divide-y overflow-y-auto">
          <RouterLink v-for="item in trip.history" :key="item.plan_id" :to="{ name: 'Result', query: { plan_id: item.plan_id } }"
            class="group flex items-center gap-3 py-4">
            <div class="grid size-10 shrink-0 place-items-center rounded-xl bg-(--tint) accent"><Route :size="20" /></div>
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-2 font-semibold group-hover:text-(--accent)">
                <span class="truncate">{{ item.city }}</span><span class="badge shrink-0">{{ item.travel_days }} 天</span>
              </div>
              <p class="muted mt-1 text-xs">{{ item.start_date }} 至 {{ item.end_date }}</p>
              <p v-if="item.overall_suggestions" class="muted mt-1 truncate text-[13px]">{{ item.overall_suggestions }}</p>
            </div>
            <ChevronRight class="muted" :size="16" />
          </RouterLink>
        </div>
        <div v-else class="flex min-h-44 flex-col items-center justify-center text-center">
          <div class="relative mb-4 grid size-16 -rotate-6 place-items-center rounded-2xl border border-teal-600/15 bg-(--tint) accent">
            <MapPinned :size="35" :stroke-width="1.5" />
            <Sparkles :size="19" class="absolute -top-1 -right-2 text-amber-500" />
          </div>
          <p class="font-medium">{{ busyHistory ? '正在加载行程…' : trip.error || '还没有行程' }}</p>
          <p class="muted mt-1.5 text-[13px]">{{ trip.error ? '请检查后端地址后刷新' : '生成后，你可以在这里继续查看和编辑' }}</p>
        </div>
      </section>
      <section class="panel">
        <RouterLink to="/knowledge" class="flex items-center justify-between hover:text-(--accent)">
          <h2 class="heading"><BookOpen />本地知识库概览</h2><ArrowUpRight class="muted" :size="18" />
        </RouterLink>
        <div class="my-5 grid grid-cols-3 divide-x rounded-xl bg-(--canvas) py-4 text-center">
          <div v-for="[count, name] in counts" :key="name">
            <strong class="text-2xl font-semibold">{{ knowledge.loadingCities || knowledge.error ? '–' : count }}</strong>
            <p class="muted mt-1 text-xs">{{ name }}</p>
          </div>
        </div>
        <p class="muted mb-4 text-[13px]">{{ knowledge.error || '导入收藏的旅行攻略，规划时优先参考本地景点和避坑建议。' }}</p>
        <RouterLink to="/knowledge" class="secondary w-full border-teal-600/20 bg-(--tint) accent"><Plus :size="17" />导入攻略</RouterLink>
      </section>
    </aside>
  </div>
</template>
