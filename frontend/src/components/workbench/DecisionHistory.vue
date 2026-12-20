<script setup lang="ts">
import { computed } from 'vue'
import { useTripStore } from '@/stores/trip'
import { decisionStatus, visitPositions } from '@/utils/tripImpact'
import type { TripPlan } from '@/types'

const props = defineProps<{
  dayIndex?: number, visitId?: string, navigable?: boolean, snapshot?: TripPlan
}>()
defineEmits<{ locate: [day: number, stop: number | null] }>()
const trip = useTripStore()
const plan = computed(() => props.snapshot ?? trip.draftPlan)
const records = computed(() => {
  const source = plan.value
  if (!source?.decisions?.length) return []
  const items = source.decisions.filter(item => props.visitId !== undefined
    ? !!props.visitId && item.visit_ids.includes(props.visitId)
    : props.dayIndex == null || item.day_indices.includes(props.dayIndex))
  if (!items.length) return []
  const visits = props.snapshot ? visitPositions(source) : trip.visitIndex
  return items.map(item => ({
    ...item, status: decisionStatus(item, source, visits),
    stops: item.visit_ids.flatMap(id => visits.get(id) ?? []),
  }))
})
</script>

<template>
  <div v-if="records.length" class="space-y-2 text-[13px]">
    <details v-for="record in records" :key="record.id" class="rounded-lg border p-3"
      :open="navigable && dayIndex != null && records.length === 1">
      <summary class="min-h-10 cursor-pointer leading-relaxed">
        <strong>{{ record.kind === 'repair' ? '时间修复' : '结构调整' }}</strong> · {{ record.summary }}
        <span class="muted block text-xs">{{ snapshot && record.status === '与当前安排一致' ? '与此版本安排一致' : record.status }}</span>
      </summary>
      <div class="mt-2 space-y-2 border-t pt-2">
        <p class="muted">{{ !snapshot && record.revision > trip.revision ? '本次草稿' : '版本 ' + record.revision }} · 当时的检查记录</p>
        <p v-for="(fact, i) in record.evidence" :key="i">{{ fact }}</p>
        <div v-for="(before, i) in record.before" :key="i" class="text-xs leading-relaxed">
          <p class="muted">调整前 {{ before }}</p>
          <p>调整后 {{ record.after[i] }}</p>
        </div>
        <p>{{ record.kind === 'repair' ? '检查范围内的硬冲突' : '结构检查项' }} {{ record.before_count }} → {{ record.after_count }}</p>
        <p v-if="record.checked_at" class="muted text-xs">复核时间 {{ record.checked_at.slice(0, 16).replace('T', ' ') }}</p>
        <div v-if="navigable" class="flex flex-wrap gap-2">
          <button v-for="d in record.day_indices.filter(index => plan?.days[index])" :key="d"
            class="chip min-h-11" @click="$emit('locate', d, null)">查看第 {{ d + 1 }} 天</button>
          <button v-for="s in record.stops" :key="s.day + ':' + s.index" class="chip min-h-11 max-w-full"
            @click="$emit('locate', s.day, s.index)">第 {{ s.day + 1 }} 天 · 第 {{ s.index + 1 }} 站 · {{ s.name }}</button>
        </div>
      </div>
    </details>
  </div>
  <p v-else-if="visitId !== undefined || navigable" class="muted">未记录当时的安排原因。</p>
</template>
