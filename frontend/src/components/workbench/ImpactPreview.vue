<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useTripStore } from '@/stores/trip'
import { affectedDays } from '@/utils/tripImpact'
import { groupWarnings } from '@/utils/tripWarnings'
import { errorMessage } from '@/services/errors'
import type { DayPlan } from '@/types'

const trip = useTripStore()
const rows = computed(() => affectedDays(trip.savedResponse?.data, trip.draftPlan))
const message = ref('')
const checking = ref(false)
watch(() => trip.draftPlan, () => { message.value = '' })
async function review() {
  if (trip.busy) return
  message.value = ''
  checking.value = true
  try {
    await trip.checkImpact(rows.value.map(r => r.index))
  } catch (error) { message.value = errorMessage(error, '复核失败，已保留当前草稿。') }
  finally { checking.value = false }
}

function minutes(day: DayPlan, key: 'total_minutes' | 'inbound_minutes' | 'outbound_minutes') {
  if (day.schedule_stale || day.timeline?.[key] == null) return '待核实'
  return day.timeline[key] + ' 分钟'
}
</script>

<template>
  <section v-if="rows.length" class="panel mb-4 space-y-3 text-[13px]" aria-label="修改影响预览">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <strong>修改影响 · {{ rows.length }} 天</strong>
      <span class="muted text-xs">已保存版本 → 当前草稿</span>
    </div>
    <div class="max-h-64 space-y-2 overflow-y-auto">
      <div v-for="row in rows" :key="row.index" class="space-y-1 rounded-xl bg-(--canvas) p-3">
        <button class="accent font-medium underline" @click="trip.selectAttraction(row.index, null)">
          第 {{ row.index + 1 }} 天 · {{ row.day.date }}
        </button>
        <p>{{ row.messages.join('，') }}</p>
        <p v-if="row.following">出发接驳 {{ minutes(row.old, 'inbound_minutes') }} → {{ minutes(row.day, 'inbound_minutes') }}</p>
        <p v-if="row.overnight">返程接驳 {{ minutes(row.old, 'outbound_minutes') }} → {{ minutes(row.day, 'outbound_minutes') }}</p>
        <p>全天时长 {{ minutes(row.old, 'total_minutes') }} → {{ minutes(row.day, 'total_minutes') }}</p>
        <p v-if="row.stale || !row.day.timeline" class="muted">尚未完成复核</p>
        <p v-else :class="{ danger: row.day.timeline.status === 'FAIL_HARD' }">
          {{ groupWarnings(row.day.warnings).conflict.length }} 项冲突 · {{ groupWarnings(row.day.warnings).unknown.length }} 项待核实
        </p>
      </div>
    </div>
    <div class="flex flex-wrap gap-2">
      <button class="secondary" :disabled="trip.busy || !trip.planId" @click="review">
        {{ checking ? '正在复核…' : '复核受影响日期' }}
      </button>
      <button class="chip" :disabled="trip.busy || !trip.canUndo" @click="trip.undo">撤销上一步</button>
    </div>
    <p v-if="message" class="danger" role="alert">{{ message }}</p>
  </section>
</template>
