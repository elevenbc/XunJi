<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { MapPin, Settings2 } from 'lucide-vue-next'
import { getRuntimeMapJsKey, RUNTIME_SETTINGS_UPDATED_EVENT } from '@/services/api'
import { useThemeStore } from '@/stores/theme'
import { useTripStore } from '@/stores/trip'
import { visitTime } from '@/utils/tripDetails'

defineEmits<{ 'open-settings': [] }>()
const trip = useTripStore()
const theme = useThemeStore()
const style = computed(() => theme.theme === 'dark' ? 'amap://styles/dark' : 'amap://styles/whitesmoke')
const all = ref(false)
const canvas = ref<HTMLDivElement>()
const key = ref(getRuntimeMapJsKey())
const failed = ref(false)
const loading = ref(false)
const stops = computed(() => trip.draftPlan?.days.flatMap((day, d) => {
  if (!all.value && d !== trip.selectedDayIndex) return []
  return day.attractions.map((stop, i) => {
    const { longitude: lng, latitude: lat } = stop.location ?? {}
    const valid = Number.isFinite(lng) && Number.isFinite(lat) && Math.abs(lng) <= 180 && Math.abs(lat) <= 90 && (lng || lat)
    return { stop, d, i, id: d + ':' + i, position: valid ? [lng, lat] : null }
  })
}) ?? [])
const points = computed(() => stops.value.filter(s => s.position !== null))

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

function focus() {
  if (!map) return
  const selected = trip.selectedAttractionKey
  popup?.close()
  for (const [id, pin] of pins) pin.style.backgroundColor = selected === id ? '#ea580c' : '#0f766e'
  const match = points.value.find(p => p.id === selected)
  if (!match?.position) return
  const content = document.createElement('div')
  content.className = 'max-w-56 rounded-xl border bg-(--surface) p-3 text-sm text-(--ink) shadow-lg'
  const title = document.createElement('strong')
  title.textContent = 'Day ' + (match.d + 1) + ' · ' + match.stop.name
  const detail = document.createElement('p')
  detail.textContent = visitTime(match.stop) || match.stop.address
  content.append(title, detail)
  popup = new sdk.InfoWindow({ isCustom: true, content, offset: new sdk.Pixel(0, -22), autoMove: false })
  map.panTo(match.position)
  popup.open(map, match.position)
}

function draw() {
  if (!map) return
  map.clearMap()
  pins.clear()
  const markers = points.value.map(({ id, d, i, position }, n) => {
    const pin = document.createElement('div')
    pin.className = 'grid size-8 cursor-pointer place-items-center rounded-full border-2 border-white text-sm font-bold text-white shadow-md'
    pin.textContent = String(all.value ? n + 1 : i + 1)
    pins.set(id, pin)
    const marker = new sdk.Marker({ position, content: pin, offset: new sdk.Pixel(-16, -16) })
    marker.on('click', () => {
      if (trip.selectedAttractionKey === id) focus()
      else trip.selectAttraction(d, i)
    })
    return marker
  })
  if (markers.length) {
    map.add(markers)
    if (!all.value && markers.length > 1) {
      map.add(new sdk.Polyline({ path: points.value.map(p => p.position), strokeColor: '#0d9488',
        strokeWeight: 5, strokeOpacity: 0.85, showDir: true, lineJoin: 'round' }))
    }
    map.setFitView(markers, true, [90, 44, 48, 44], 15)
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
watch([points, () => trip.selectedAttractionKey], ([next], [previous]) => {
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
  <section class="flex h-full min-h-0 flex-col gap-3">
    <div class="flex flex-wrap items-center gap-2">
      <button class="chip" :aria-pressed="!all" @click="all = false">当天路线</button>
      <button class="chip" :aria-pressed="all" @click="all = true">全程景点</button>
      <span class="ml-auto text-xs muted">{{ all ? '全程' : 'Day ' + (trip.selectedDayIndex + 1) }} · {{ points.length }} 个坐标</span>
    </div>
    <div class="relative min-h-[380px] flex-1 overflow-hidden rounded-xl bg-(--canvas)">
      <div ref="canvas" class="h-full w-full" style="width: 100%; height: 100%" aria-label="高德地图" />
      <div v-if="!key || failed || !points.length" class="absolute inset-0 overflow-auto bg-(--canvas) p-4">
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
