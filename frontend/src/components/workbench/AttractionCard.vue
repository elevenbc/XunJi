<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ArrowUp, ArrowDown, Clock3, GripVertical, Lock, LockOpen, Trash2 } from 'lucide-vue-next'
import type { Attraction, TripWarning } from '@/types'
import { fetchAttractionPhoto, RUNTIME_SETTINGS_UPDATED_EVENT } from '@/services/api'
import { visitTime } from '@/utils/tripDetails'
import VisitEvidence from './VisitEvidence.vue'
import { warningKind, warningLabels } from '@/utils/tripWarnings'
import type { DayEdit } from './dayEdits'

const props = defineProps<{
  stop: Attraction
  index: number
  count: number
  allowEmpty?: boolean
  dayIndex: number
  city?: string
  active: boolean
  isFocus?: boolean
  busy: boolean
  warnings?: TripWarning[]
}>()
const emit = defineEmits<{ select: []; edit: [edit: DayEdit]; 'edit-stop': []; locate: []; check: []; relations: [] }>()
const alerts = computed(() => props.warnings?.filter(w => w.attraction_index === props.index))
const over = ref(false)
const card = ref<HTMLElement>()
const inView = ref(false)
const photoUrl = ref('')
const loaded = ref(false)
const photoRevision = ref(0)
function reloadPhoto() { photoRevision.value++ }
let observer: IntersectionObserver | undefined

onMounted(() => {
  globalThis.window?.addEventListener(RUNTIME_SETTINGS_UPDATED_EVENT, reloadPhoto)
  if (!card.value) return
  if (typeof IntersectionObserver === 'undefined') {
    inView.value = typeof window !== 'undefined'
    return
  }
  observer = new IntersectionObserver(entries => {
    if (!entries.some(entry => entry.isIntersecting)) return
    inView.value = true
    observer?.disconnect()
  }, { rootMargin: '160px' })
  observer.observe(card.value)
})
onUnmounted(() => {
  observer?.disconnect()
  globalThis.window?.removeEventListener(RUNTIME_SETTINGS_UPDATED_EVENT, reloadPhoto)
})
watch([inView, () => props.stop.name, () => props.stop.image_url, () => props.city, photoRevision],
  async ([visible, name, image, city], _, cleanup) => {
    if (image || !visible) {
      photoUrl.value = image || ''
      return
    }
    let active = true
    cleanup(() => { active = false })
    photoUrl.value = ''
    const url = await fetchAttractionPhoto(name, city)
    if (active) photoUrl.value = url
  }, { immediate: true })
watch(photoUrl, () => { loaded.value = false })

function updateNumber(type: 'duration' | 'price', event: Event) {
  const input = event.target as HTMLInputElement
  if (!input.reportValidity() || !Number.isFinite(input.valueAsNumber)) {
    input.value = String(type === 'duration' ? props.stop.visit_duration : props.stop.ticket_price ?? 0)
    return
  }
  emit('edit', { type, index: props.index, value: input.valueAsNumber })
}

const dragType = 'application/x-trip-stop'
function drag(event: DragEvent) {
  if (!event.dataTransfer) return
  event.dataTransfer.effectAllowed = 'move'
  event.dataTransfer.setData(dragType, props.dayIndex + ':' + props.index)
}
function drop(event: DragEvent) {
  over.value = false
  const data = event.dataTransfer?.getData(dragType)
  if (!data || props.busy) return
  const [day, index] = data.split(':').map(Number)
  if (day === props.dayIndex) emit('edit', { type: 'move', index, to: props.index })
}
</script>

<template>
  <article ref="card" :data-stop="index" :aria-current="active ? 'step' : undefined" tabindex="-1"
    class="relative cursor-pointer scroll-mt-20 rounded-2xl border bg-(--surface) p-4 shadow-xs sm:p-5"
    :class="[active || over ? 'border-teal-600 ring-2 ring-teal-500/20' : 'hover:border-teal-500/60',
      { 'border-l-4 border-l-amber-500': isFocus }]"
    @click="emit('select')" @dragover.prevent="over = !busy" @dragleave="over = false" @drop.prevent="drop">
    <div class="flex items-center gap-2">
      <span class="grid size-7 shrink-0 place-items-center rounded-full bg-teal-600 text-sm font-bold text-white">{{ index + 1 }}</span>
      <span class="badge tabular-nums"><Clock3 :size="13" />{{ visitTime(stop) || '时间待核实' }}</span>
      <span v-if="stop.category" class="muted truncate text-xs">{{ stop.category }}</span>
      <span class="muted ml-auto cursor-grab p-1 active:cursor-grabbing" :draggable="!busy"
        title="拖动调整顺序" @dragstart="drag"><GripVertical :size="18" /></span>
    </div>
    <div class="mt-3 flex items-start gap-3">
      <div class="min-w-0 flex-1">
        <div class="flex flex-wrap items-center gap-2">
          <h3 class="text-lg font-semibold"><button class="text-left">{{ stop.name }}</button></h3>
          <span v-if="isFocus" class="rounded-md bg-amber-500/15 px-2 py-1 text-xs font-medium text-amber-900 dark:text-amber-200">★ 备注重点</span>
          <span v-if="stop.reservation_required" class="rounded-md bg-rose-50 px-2 py-1 text-xs danger dark:bg-rose-950/60"
            :title="stop.reservation_tips">需预约</span>
          <Lock v-if="stop.locked" :size="15" class="accent" />
        </div>
        <p v-if="stop.address" class="muted text-xs">{{ stop.address }}</p>
        <p v-if="stop.description" class="mt-2 text-[13px]">{{ stop.description }}</p>
      </div>
      <img v-if="photoUrl" v-show="loaded" :key="photoUrl" :src="photoUrl" :alt="stop.name"
        class="h-20 w-24 shrink-0 rounded-xl object-cover sm:h-22 sm:w-28" referrerpolicy="no-referrer"
        @load="loaded = true" @error="photoUrl = ''" />
    </div>
    <p class="muted mt-2 text-xs leading-5">高德 · {{ stop.opening_hours?.weekly_text || '开放时间待核实' }}</p>
    <p v-if="stop.reservation_tips" class="mt-1 text-[13px] accent">预约提示 · {{ stop.reservation_tips }}</p>
    <div v-for="(w, n) in alerts" :key="n" class="mt-2 flex flex-wrap items-center justify-between gap-2 text-[13px]"
      :class="warningKind(w.code) === 'notice' ? 'muted' : warningKind(w.code) === 'unknown' ? 'warning' : 'danger'">
      <span>{{ warningLabels[warningKind(w.code)] }} · {{ w.message }}</span>
      <button v-if="w.code === 'location_outlier'" class="primary min-h-8 text-xs" :disabled="busy"
        @click.stop="emit('edit-stop')">一键纠偏定位</button>
    </div>
    <VisitEvidence :stop="stop" :day-index="dayIndex" :index="index"
      @locate="emit('locate')" @check="emit('check')" @relations="emit('relations')" />
    <fieldset :disabled="busy" class="mt-4 flex flex-wrap items-center gap-2 border-t pt-3 text-xs muted" @click.stop>
      <label class="flex items-center gap-1">游览
        <input type="number" min="1" max="1440" required class="field min-h-9 w-[4.5rem] px-1.5 py-1"
          :value="stop.visit_duration" @change="updateNumber('duration', $event)" />分钟
      </label>
      <label class="flex items-center gap-1">门票 ¥
        <input type="number" min="0" step="0.01" required class="field min-h-9 w-20 px-1.5 py-1"
          :value="stop.ticket_price ?? 0" @change="updateNumber('price', $event)" />
      </label>
      <button class="chip accent min-h-9" @click="emit('edit-stop')">编辑/纠偏</button>
      <div class="ml-auto flex">
        <button class="icon-btn" :class="{ 'accent bg-(--tint)': stop.locked }" :title="stop.locked ? '解锁' : '锁定'"
          :aria-pressed="!!stop.locked" @click="emit('edit', { type: 'lock', index })">
          <Lock v-if="stop.locked" :size="16" /><LockOpen v-else :size="16" />
        </button>
        <button class="icon-btn" title="上移" :disabled="index === 0" @click="emit('edit', { type: 'move', index, to: index - 1 })"><ArrowUp :size="16" /></button>
        <button class="icon-btn" title="下移" :disabled="index === count - 1" @click="emit('edit', { type: 'move', index, to: index + 1 })"><ArrowDown :size="16" /></button>
        <button class="icon-btn hover:text-rose-600" title="删除" :disabled="count <= 1 && !allowEmpty" @click="emit('edit', { type: 'delete', index })"><Trash2 :size="16" /></button>
      </div>
    </fieldset>
  </article>
</template>
