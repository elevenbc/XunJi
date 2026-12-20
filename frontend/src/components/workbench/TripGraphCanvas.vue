<script setup lang="ts">
import { ref, watch } from 'vue'
import { useTripStore } from '@/stores/trip'
import FullTripGraph from './FullTripGraph.vue'
import TripOverview from './TripOverview.vue'
import LocalRelations from './LocalRelations.vue'
import PlanHistory from './PlanHistory.vue'
import type { GraphMode } from './graphProjection'

const mode = defineModel<GraphMode>({ default: 'overview' })
defineEmits<{ timeline: [] }>()
const trip = useTripStore()
const tabs = { overview: '全程总览', local: '局部关系', history: '决策回顾', full: '完整图谱' }
const panel = ref<HTMLElement>()
function focusPanel() {
  panel.value?.querySelector<HTMLElement>('select, button')?.focus?.()
}
defineExpose({ focusPanel })
watch([mode, () => trip.selectedAttractionKey, () => trip.selectedDayIndex], ([page]) => {
  if (panel.value && page === 'local') panel.value.scrollTop = 0
}, { flush: 'post' })
</script>

<template>
  <section class="flex min-h-0 min-w-0 flex-1 flex-col gap-2 text-[13px] wrap-anywhere">
    <nav class="grid shrink-0 grid-cols-4 gap-1" aria-label="图谱视图">
      <button v-for="(name, id) in tabs" :key="id" class="chip min-h-11 px-0 text-xs"
        :aria-pressed="mode === id" @click="mode = id">{{ name }}</button>
    </nav>
    <div ref="panel" class="min-h-0 flex-1 overflow-y-auto overscroll-contain">
      <TripOverview v-if="mode === 'overview'" @open="mode = 'local'" />
      <LocalRelations v-else-if="mode === 'local'" @timeline="$emit('timeline')" />
      <PlanHistory v-else-if="mode === 'history'" @open="mode = 'local'" />
      <FullTripGraph v-else />
    </div>
  </section>
</template>
