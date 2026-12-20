<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useTripStore } from '@/stores/trip'
import { groupWarnings } from '@/utils/tripWarnings'
import { overviewRows } from './graphProjection'

const emit = defineEmits<{ open: [] }>()
const trip = useTripStore()
const rows = computed(() => trip.draftPlan ? overviewRows(trip.draftPlan, trip.selectedAttractionKey) : [])
const alerts = computed(() => groupWarnings(trip.draftPlan?.days.flatMap(d => d.warnings ?? [])))
const list = ref<HTMLElement>()
function reveal() {
  list.value?.querySelector('[aria-current=step]')?.scrollIntoView?.({ block: 'nearest' })
}
onMounted(reveal)
watch(() => trip.selectedDayIndex, reveal, { flush: 'post' })
function open(i: number, j: number | null) {
  trip.selectAttraction(i, j)
  emit('open')
}
</script>

<template>
  <div class="flex flex-wrap gap-2 py-2">
    <span class="badge" :class="{ danger: alerts.conflict.length }">确认冲突 {{ alerts.conflict.length }}</span>
    <span class="badge" :class="{ 'text-amber-700 dark:text-amber-300': alerts.unknown.length }">待核实 {{ alerts.unknown.length }}</span>
    <span class="badge">建议与说明 {{ alerts.notice.length }}</span>
  </div>
  <ol ref="list" class="ml-2 border-l border-teal-600/40 pl-4" aria-label="按日期浏览行程">
    <li v-for="row in rows" :key="row.i" :aria-current="row.i === trip.selectedDayIndex ? 'step' : undefined"
      class="relative my-2 space-y-1 rounded-xl border px-3 py-2 aria-[current=step]:border-teal-600">
      <span class="absolute top-6 -left-[23px] size-2.5 rounded-full bg-teal-600" />
      <button class="flex min-h-11 w-full flex-wrap items-center gap-2 text-left" @click="open(row.i, null)">
        <strong>第 {{ row.i + 1 }} 天 · {{ row.city }}</strong>
        <span class="muted">{{ row.date }}</span>
        <span class="accent ml-auto">查看当天 ›</span>
      </button>
      <p v-if="row.transfer" class="accent">转场 · {{ row.transfer }}</p>
      <div v-if="row.count" class="flex flex-wrap items-center gap-1">
        <template v-for="(stop, k) in row.stops" :key="stop.j">
          <span v-if="k" class="muted">{{ stop.j > row.stops[k - 1].j + 1 ? '⋯' : '→' }}</span>
          <button class="chip min-h-11 max-w-full whitespace-normal"
            :aria-pressed="trip.selectedAttractionKey === row.i + ':' + stop.j"
            @click="open(row.i, stop.j)">{{ stop.name }}</button>
        </template>
        <span class="muted text-xs">共 {{ row.count }} 站</span>
      </div>
      <p v-if="row.overnight">夜宿 · {{ row.overnight }}</p>
      <p class="flex flex-wrap gap-x-3 font-medium">
        <span v-if="row.conflict" class="danger">{{ row.conflict }} 项冲突</span>
        <span v-if="row.unknown" class="text-amber-700 dark:text-amber-300">{{ row.unknown }} 项待核实</span>
        <span v-if="row.stale" class="muted">安排已变动，待复核</span>
      </p>
    </li>
  </ol>
</template>
