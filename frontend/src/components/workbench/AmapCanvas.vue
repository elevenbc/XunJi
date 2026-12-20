<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { MapPin, Settings2 } from 'lucide-vue-next'
import { getRuntimeMapJsKey, RUNTIME_SETTINGS_UPDATED_EVENT } from '@/services/api'
import { useThemeStore } from '@/stores/theme'
import { useTripStore } from '@/stores/trip'
import type { SourceReference } from '@/types'
import { resolveDayEndpoints, sourceNames, stopPosition, visitTime, type Position } from '@/utils/tripDetails'

defineEmits<{ 'open-settings': [] }>()
const trip = useTripStore()
const theme = useThemeStore()
const style = computed(() => theme.theme === 'dark' ? 'amap://styles/dark' : 'amap://styles/whitesmoke')
const all = ref(false)
const canvas = ref<HTMLDivElement>()
const key = ref(getRuntimeMapJsKey())
const failed = ref(false)
const loading = ref(false)
const DAY_COLORS = ['#0d9488', '#4f46e5', '#d97706', '#e11d48', '#7c3aed', '#0284c7']
const includeHotels = ref(true)
const routes = computed(() => {
  const plan = trip.draftPlan
  if (!plan) return []
  return plan.days.flatMap((day, d) => {
    if (!all.value && d !== trip.selectedDayIndex) return []
    const { startAnchor, endAnchor, startHotel, endHotel } = resolveDayEndpoints(plan, d)
    const origin = startAnchor?.kind === 'hotel' ? startAnchor : startHotel
    const destination = endAnchor?.kind === 'hotel' ? endAnchor : endHotel
    const start = includeHotels.value ? origin : null
    const end = includeHotels.value ? destination : null
    const shared = !!(start && end && start.position[0] === end.position[0] && start.position[1] === end.position[1])
    const stops = day.attractions.map((stop, i) => ({
      stop, d, i, id: d + ':' + i, position: stopPosition(stop.location),
    }))
    const points = stops.filter((p): p is typeof p & { position: Position } => p.position !== null)
    const path = points.map(p => p.position)
    const fullPath = [...(start ? [start.position] : []), ...path, ...(end ? [end.position] : [])]
    return [{
      d, day, stops, points, path, fullPath, start, end, shared, startAnchor, endAnchor,
      hasHotel: !!(origin || destination),
      color: DAY_COLORS[d % DAY_COLORS.length], city: day.city || plan.city,
    }]
  })
})
type Route = typeof routes.value[number]
const stops = computed(() => routes.value.flatMap(r => r.stops))
const pointCount = computed(() => routes.value.reduce((sum, r) =>
  sum + r.points.length + Number(!!r.start) + Number(!!r.end && !r.shared), 0))
const chain = computed(() => {
  const route = routes.value[0]
  if (!route || all.value) return []
  const labels = route.stops.map(s => s.stop.name)
  const start = route.start?.label ?? (route.startAnchor?.kind === 'label' ? route.startAnchor.label : '')
  const end = route.end?.label ?? (route.endAnchor?.kind === 'label' ? route.endAnchor.label : '')
  if (start && start !== labels[0]) labels.unshift(start)
  if (end && end !== labels[labels.length - 1]) labels.push(end)
  return labels
})

function selectDay(d: number) {
  trip.selectAttraction(d, null)
  all.value = false
}

// The loader has no instance typings. Keep the small API surface here and out of reactive state.
interface MapInstance {
  panTo(position: number[]): void
  add(overlays: unknown): void
  setMapStyle(style: string): void
  setFitView(markers: unknown[], immediate: boolean, padding: number[], maxZoom: number): void
  clearMap(): void
  destroy(): void
}
interface Popup {
  open(map: MapInstance, position: number[]): void
  close(): void
}
interface MapSDK {
  Map: new (element: HTMLElement, options: object) => MapInstance
  Marker: new (options: object) => { on(event: 'click', handler: () => void): void }
  Polyline: new (options: object) => object
  Pixel: new (x: number, y: number) => object
  InfoWindow: new (options: object) => Popup
}
let sdk: MapSDK
let map: MapInstance | undefined
let popup: Popup | undefined
let generation = 0
const pins = new Map<string, HTMLElement>()

function showPopup(position: Position, heading: string, detail: string, source?: SourceReference) {
  if (!map) return
  popup?.close()
  const content = document.createElement('div')
  content.className = 'w-max max-w-60 whitespace-normal rounded-xl border bg-(--surface) p-3 text-sm text-(--ink) shadow-lg'
  const title = document.createElement('strong')
  title.textContent = heading
  const description = document.createElement('p')
  description.className = 'muted mt-1 text-xs'
  description.textContent = detail
  content.append(title, description)
  if (source) {
    const evidence = document.createElement('p')
    evidence.className = 'mt-2 border-t pt-2 text-xs leading-relaxed'
    const badge = document.createElement('span')
    badge.className = 'badge'
    badge.textContent = '来源：' + sourceNames[source.kind]
    evidence.append(badge, ' · ' + source.title)
    content.append(evidence)
  }
  popup = new sdk.InfoWindow({ isCustom: true, content, offset: new sdk.Pixel(0, -22), autoMove: false })
  map.panTo(position)
  popup.open(map, position)
}

function focus() {
  const selected = trip.selectedAttractionKey
  popup?.close()
  for (const [id, pin] of pins) pin.style.outline = selected === id ? '3px solid #ea580c' : ''
  const match = stops.value.find(p => p.id === selected)
  if (!match?.position) return
  showPopup(match.position, 'Day ' + (match.d + 1) + ' · ' + match.stop.name,
    visitTime(match.stop) || match.stop.address || '时间待核实', match.stop.sources?.[0])
}

function makeMarker(position: Position, label: string, color: string, onClick: () => void, id?: string) {
  const pin = document.createElement('div')
  pin.className = 'grid h-8 min-w-8 w-max cursor-pointer place-items-center whitespace-nowrap rounded-full border-2 border-white px-2 text-xs font-bold text-white shadow-md'
  pin.style.background = color
  pin.textContent = label
  if (id) pins.set(id, pin)
  const marker = new sdk.Marker({ position, content: pin, anchor: 'center' })
  marker.on('click', onClick)
  return marker
}

function routeMarkers(route: Route) {
  const { d, day, color, start, end, shared, points } = route
  const prefix = all.value ? 'D' + (d + 1) + '·' : ''
  const markers = points.map(({ id, i, position }, n) => {
    let label = prefix + (i + 1)
    if (!all.value && !start && route.startAnchor?.kind !== 'label' && n === 0) label = '起·' + (i + 1)
    else if (!all.value && !end && route.endAnchor?.kind !== 'label' && n === points.length - 1 && n > 0) label = '终·' + (i + 1)
    return makeMarker(position, label, all.value ? color : '#0d9488', () => {
      if (trip.selectedAttractionKey === id) focus()
      else trip.selectAttraction(d, i)
    }, id)
  })
  if (start) {
    const background = shared ? 'linear-gradient(110deg,#059669 48%,#4f46e5 52%)' : '#059669'
    markers.push(makeMarker(start.position, prefix + (shared ? '起/终' : '起'), all.value ? color : background,
      () => showPopup(start.position, '当日起点 · ' + start.label + ' (' +
        (day.timeline ? day.timeline.suggested_departure || '待定' : day.start_time || '09:00') + ' 出发)',
        shared ? '当日终点 · ' + end?.label : start.address)))
  }
  if (end && !shared) {
    markers.push(makeMarker(end.position, prefix + '终', all.value ? color : '#4f46e5',
      () => showPopup(end.position, '当日终点 · ' + end.label, end.address)))
  }
  return markers
}

function line(path: Position[], strokeColor: string, kind: 'sightseeing' | 'hotel' | 'transfer' = 'sightseeing') {
  if (path.length < 2) return
  const transfer = kind === 'transfer'
  map?.add(new sdk.Polyline({
    path, strokeColor, strokeStyle: kind === 'sightseeing' ? 'solid' : 'dashed', showDir: !transfer,
    strokeWeight: transfer ? 3 : 5, strokeOpacity: transfer ? 0.65 : 0.88, lineJoin: 'round',
  }))
}

function draw() {
  if (!map) return
  map.clearMap()
  pins.clear()
  const markers = routes.value.flatMap(routeMarkers)
  let previous: Position | undefined
  for (const { start, end, path, fullPath, color, shared } of routes.value) {
    if (all.value && fullPath.length) {
      if (previous && (previous[0] !== fullPath[0][0] || previous[1] !== fullPath[0][1]))
        line([previous, fullPath[0]], '#64748b', 'transfer')
      line(fullPath, color)
      previous = fullPath[fullPath.length - 1]
    } else if (path.length) {
      if (start) line([start.position, path[0]], '#10b981', 'hotel')
      line(path, '#0d9488')
      if (end) line([path[path.length - 1], end.position], '#6366f1', 'hotel')
    } else if (start && end && !shared) {
      line(fullPath, '#64748b', 'transfer')
    }
  }
  if (markers.length) {
    map.add(markers)
    map.setFitView(markers, true, [90, 52, 48, 52], 15)
  }
  focus()
}

function dispose() {
  generation++
  popup?.close()
  popup = undefined
  map?.destroy()
  map = undefined
  pins.clear()
}

async function initialize() {
  dispose()
  key.value = getRuntimeMapJsKey()
  failed.value = false
  loading.value = !!key.value
  if (!key.value) return
  const current = generation
  try {
    const { default: loader } = await import('@amap/amap-jsapi-loader')
    const api = await loader.load({ key: key.value, version: '2.0' })
    if (current !== generation || !canvas.value) return
    sdk = api
    map = new sdk.Map(canvas.value, { mapStyle: style.value, resizeEnable: true, zoom: 11 })
    draw()
  } catch {
    if (current === generation) {
      loading.value = false
      failed.value = true
      dispose()
    }
  } finally {
    if (current === generation) loading.value = false
  }
}

watch(style, value => map?.setMapStyle(value))
watch([routes, () => trip.selectedAttractionKey], ([next], [previous]) => {
  if (next !== previous) draw()
  else focus()
}, { flush: 'post' })
onMounted(() => {
  initialize()
  globalThis.window?.addEventListener(RUNTIME_SETTINGS_UPDATED_EVENT, initialize)
})
onUnmounted(() => {
  globalThis.window?.removeEventListener(RUNTIME_SETTINGS_UPDATED_EVENT, initialize)
  dispose()
})
</script>

<template>
  <section class="flex h-full min-h-0 flex-col gap-3 overflow-y-auto">
    <div class="flex shrink-0 flex-wrap items-center gap-2">
      <button class="chip" :aria-pressed="!all" @click="all = false">当天路线</button>
      <button class="chip" :aria-pressed="all" @click="all = true; trip.selectAttraction(trip.selectedDayIndex, null)">全程路线</button>
      <button v-if="!all && routes[0]?.hasHotel" class="chip" :aria-pressed="includeHotels"
        @click="includeHotels = !includeHotels">含酒店起终点</button>
      <span class="ml-auto text-xs muted">{{ all ? '全程' : 'Day ' + (trip.selectedDayIndex + 1) }} · {{ pointCount }} 个坐标</span>
    </div>
    <nav v-if="all" aria-label="全程路线图例" class="flex shrink-0 flex-wrap items-center gap-2">
      <button v-for="route in routes" :key="route.d" class="chip text-xs" @click="selectDay(route.d)">
        <span class="size-2.5 rounded-full" :style="{ backgroundColor: route.color }"></span>
        Day {{ route.d + 1 }} {{ route.day.zone || route.city }}
      </button>
      <span class="muted flex shrink-0 items-center gap-1.5 text-xs"><span class="w-5 border-t-2 border-dashed border-slate-500"></span>跨日衔接</span>
    </nav>
    <ol v-else-if="chain.length" aria-label="当日路线" class="flex shrink-0 items-center gap-2 overflow-x-auto rounded-lg bg-(--canvas) px-3 py-2 text-xs">
      <li v-for="(label, i) in chain" :key="i" class="flex shrink-0 items-center whitespace-nowrap">
        <span v-if="i" class="muted mr-2" aria-hidden="true">→</span>
        <strong v-if="!i" class="text-emerald-700 dark:text-emerald-300">{{ chain.length === 1 ? '起终点：' : '起点：' }}</strong>
        <strong v-else-if="i === chain.length - 1" class="text-indigo-700 dark:text-indigo-300">终点：</strong>
        {{ label }}
      </li>
    </ol>
    <p v-if="!all && (routes[0]?.day.zone || routes[0]?.day.overnight_zone)" class="muted text-xs">
      {{ routes[0]?.day.zone }} <span v-if="routes[0]?.day.overnight_zone"> · 夜宿 {{ routes[0].day.overnight_zone }}</span>
    </p>
    <div class="relative min-h-[380px] flex-1 overflow-hidden rounded-xl bg-(--canvas)">
      <div ref="canvas" class="h-full w-full" style="width: 100%; height: 100%" aria-label="高德地图" />
      <div v-if="!key || failed || !pointCount" class="absolute inset-0 overflow-auto bg-(--canvas) p-4">
        <div class="mb-4 flex flex-wrap items-center gap-2">
          <MapPin class="accent" :size="20" />
          <strong>{{ !key ? '尚未配置高德地图 JS Key' : failed ? '地图加载失败，请检查密钥和网络' : '暂无可用坐标' }}</strong>
          <button class="chip ml-auto" @click="$emit('open-settings')"><Settings2 :size="15" />打开设置</button>
        </div>
        <ol class="space-y-2">
          <li v-for="s in stops" :key="s.id">
            <button class="chip w-full flex-wrap justify-start gap-2 py-3 text-left"
              :aria-pressed="trip.selectedAttractionKey === s.id" @click="trip.selectAttraction(s.d, s.i)">
              <span class="badge">D{{ s.d + 1 }} · {{ s.i + 1 }}</span>{{ s.stop.name }}
              <span class="muted ml-auto text-xs tabular-nums">{{ s.position?.map(v => v.toFixed(5)).join(', ') || '坐标待核实' }}</span>
            </button>
          </li>
        </ol>
      </div>
      <p v-else-if="loading" class="absolute inset-0 grid place-items-center muted">正在加载高德地图…</p>
    </div>
    <p v-if="!all && key && !failed" class="text-xs muted">连线表示游览顺序，实际路程请以导航为准。</p>
  </section>
</template>
