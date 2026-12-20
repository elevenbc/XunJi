<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { CalendarDays, MapPinned, Network, Wallet } from 'lucide-vue-next'
import WorkbenchToolbar from '@/components/workbench/WorkbenchToolbar.vue'
import DayTimelinePane from '@/components/workbench/DayTimelinePane.vue'
import AmapCanvas from '@/components/workbench/AmapCanvas.vue'
import TripGraphCanvas from '@/components/workbench/TripGraphCanvas.vue'
import type { GraphMode } from '@/components/workbench/graphProjection'
import BudgetWeatherPanel from '@/components/workbench/BudgetWeatherPanel.vue'
import { cachedTrip, cacheTrip, currentPlanId } from '@/platform/tripSession'
import { useTripStore } from '@/stores/trip'
import { errorMessage } from '@/services/errors'

defineEmits<{ 'open-settings': [] }>()
const trip = useTripStore()
const route = useRoute()
const router = useRouter()
const planId = computed(() => {
  const id = route.query.plan_id
  return (Array.isArray(id) ? id[0] : id) || trip.planId || currentPlanId()
})
const retry = ref(0)
const opening = ref(false)
const failure = ref('')
const ready = computed(() => trip.draftPlan?.days.length && planId.value === trip.planId)
const panes = [
  { id: 'map', name: '高德地图', short: '地图', icon: MapPinned },
  { id: 'graph', name: '行程语义图谱', short: '图谱', icon: Network },
  { id: 'budget', name: '预算与天气', short: '预算天气', icon: Wallet },
] as const
type Pane = typeof panes[number]['id']
const panel = ref<Pane>('map')
const graphMode = ref<GraphMode>('overview')
const graphPane = ref<InstanceType<typeof TripGraphCanvas>>()
async function showGraph(mode: GraphMode) {
  graphMode.value = mode
  switchPane('graph')
  await nextTick()
  graphPane.value?.focusPanel()
}
const timeline = ref(true)
const dayPane = ref<InstanceType<typeof DayTimelinePane>>()
async function returnToTimeline() {
  timeline.value = true
  await nextTick()
  dayPane.value?.focusSelection()
}
const desktop = ref(true)
const showTimeline = computed(() => desktop.value || timeline.value)
const showPanel = computed(() => desktop.value || !timeline.value)
let media: MediaQueryList | undefined
function resize() { desktop.value = media?.matches ?? true }
function switchPane(id: Pane) {
  panel.value = id
  timeline.value = false
}

async function open(id: string, signal: AbortSignal) {
  try {
    if (!ready.value) {
      const cached = cachedTrip(id)
      if (cached) trip.setTripResponse(cached)
      else if (id) {
        // Store fetches revisions as part of a network restore.
        await trip.loadPlanById(id, signal)
        return
      } else if (router.hasRoute('Home')) {
        await router.replace({ name: 'Home' })
        return
      }
    }
    if (trip.planId) await trip.loadRevisions()
  } catch (error) {
    if (!signal.aborted) failure.value = errorMessage(error, '未能打开行程，请稍后重试。')
  } finally {
    if (!signal.aborted) opening.value = false
  }
}

watch(() => trip.savedResponse, response => {
  if (response?.data && response.plan_id === planId.value) cacheTrip(response, trip.planId)
}, { flush: 'post' })

onMounted(() => {
  media = globalThis.window?.matchMedia?.('(min-width: 64rem)')
  resize()
  media?.addEventListener('change', resize)
  watch([planId, retry], ([id], _, cleanup) => {
    const controller = new AbortController()
    failure.value = ''
    timeline.value = true
    graphMode.value = 'overview'
    opening.value = true
    // A query change can arrive while the previous SSE stream is closing.
    const stop = trip.busy ? watch(() => trip.busy, busy => {
      if (!busy) {
        stop?.()
        open(id, controller.signal)
      }
    }) : undefined
    cleanup(() => { controller.abort(); stop?.() })
    if (!trip.busy) open(id, controller.signal)
  }, { immediate: true })
})
onUnmounted(() => media?.removeEventListener('change', resize))
</script>

<template>
  <div v-if="ready" :key="trip.planId" class="flex h-[calc(100dvh-57px)] min-h-0 flex-col">
    <WorkbenchToolbar />
    <nav class="mx-3 mt-3 grid shrink-0 grid-cols-4 rounded-xl border bg-(--surface) p-1 lg:hidden" aria-label="工作台视图">
      <button class="chip min-h-10 border-transparent px-0" :aria-pressed="timeline" @click="timeline = true">时间轴</button>
      <button v-for="tab in panes" :key="tab.id" class="chip min-h-10 border-transparent px-0"
        :aria-pressed="!timeline && panel === tab.id" @click="switchPane(tab.id)">{{ tab.short }}</button>
    </nav>
    <div class="grid min-h-0 flex-1 grid-cols-1 grid-rows-1 gap-4 px-2 lg:grid-cols-12 lg:px-5">
      <DayTimelinePane ref="dayPane" v-show="showTimeline" :visible="showTimeline" class="lg:col-span-6"
        @graph="showGraph" @locate-stop="switchPane('map')" @open-settings="$emit('open-settings')" />
      <aside v-if="showPanel" class="panel my-3 flex min-h-0 flex-col gap-4 p-3 sm:p-4 lg:sticky lg:top-3 lg:col-span-6 lg:mb-5">
        <nav class="hidden shrink-0 gap-2 border-b pb-3 lg:flex" aria-label="行程详情">
          <button v-for="tab in panes" :key="tab.id" class="chip min-h-10"
            :aria-pressed="panel === tab.id" @click="panel = tab.id">
            <component :is="tab.icon" :size="16" />{{ tab.name }}
          </button>
        </nav>
        <div class="flex min-h-0 flex-1 flex-col">
          <AmapCanvas v-if="panel === 'map'" @open-settings="$emit('open-settings')" />
          <TripGraphCanvas v-else-if="panel === 'graph'" ref="graphPane" v-model="graphMode" @timeline="returnToTimeline" />
          <BudgetWeatherPanel v-else />
        </div>
      </aside>
    </div>
  </div>
  <div v-else-if="!failure && opening" class="grid gap-5 p-6 lg:grid-cols-2" role="status">
    <div class="space-y-4">
      <p class="accent">{{ trip.activeTask?.message || '正在打开行程…' }}</p>
      <div v-for="i in 3" :key="i" class="panel h-36 animate-pulse" />
    </div>
    <div class="panel hidden animate-pulse lg:block" />
  </div>
  <section v-else class="panel mx-auto mt-12 max-w-md space-y-4 text-center">
    <CalendarDays :size="36" class="mx-auto accent" />
    <h1 class="text-xl font-semibold">{{ failure || '还没有可查看的行程' }}</h1>
    <div class="flex justify-center gap-3">
      <button v-if="failure" class="secondary" @click="retry++">重试</button>
      <RouterLink to="/" class="primary">返回首页规划</RouterLink>
    </div>
  </section>
</template>
