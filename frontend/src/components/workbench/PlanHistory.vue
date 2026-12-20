<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { getPlanRevision } from '@/services/api'
import { errorMessage } from '@/services/errors'
import { useTripStore } from '@/stores/trip'
import type { TripPlan } from '@/types'
import ComparisonSnapshot from './ComparisonSnapshot.vue'
import DecisionHistory from './DecisionHistory.vue'
import SourceList from './SourceList.vue'

const emit = defineEmits<{ open: [] }>()
const trip = useTripStore()
const revision = ref(0)
const snapshot = shallowRef<TripPlan>()
const error = ref('')
const retry = ref(0)
const plan = computed(() => revision.value ? snapshot.value : trip.draftPlan)
const position = ref({ day: 0, stop: null as number | null })
const day = computed(() => snapshot.value?.days[position.value.day])
const stop = computed(() => position.value.stop == null ? null : day.value?.attractions[position.value.stop])
const detail = ref<HTMLElement>()

// Reading a revision must never run the store's editable preview/undo flow.
watch([() => trip.planId, revision, retry], async ([id, rev], _, cleanup) => {
  error.value = ''
  snapshot.value = undefined
  position.value = { day: 0, stop: null }
  if (!rev) return
  const controller = new AbortController()
  cleanup(() => controller.abort())
  try {
    const response = await getPlanRevision(id, rev, controller.signal)
    if (controller.signal.aborted) return
    if (!response.success || response.plan_id !== id || response.revision !== rev || !response.data)
      throw new Error('版本信息不匹配，请重试。')
    snapshot.value = response.data
  } catch (e) {
    if (!controller.signal.aborted) error.value = errorMessage(e, '无法读取此版本。')
  }
})

async function locate(d: number, j: number | null) {
  if (!revision.value) {
    trip.selectAttraction(d, j)
    emit('open')
    return
  }
  position.value = { day: d, stop: j }
  await nextTick()
  detail.value?.focus?.()
}
</script>

<template>
  <section class="space-y-3 pb-3" aria-label="全程决策回顾">
    <label class="block">选择回顾范围
      <select :value="revision" class="field mt-1 min-h-11" aria-label="选择回顾范围"
        @change="revision = Number(($event.target as HTMLSelectElement).value)">
        <option :value="0">当前安排（含未保存修改）</option>
        <option v-for="item in trip.revisions" :key="item.revision" :value="item.revision">
          版本 {{ item.revision }} · {{ item.change_summary }} · {{ item.created_at.slice(0, 10) }}
        </option>
      </select>
    </label>
    <p v-if="error" role="alert">{{ error }} <button class="chip min-h-11" @click="retry++">重新读取</button></p>
    <p v-else-if="!plan" role="status">读取版本中…</p>
    <template v-else>
      <p v-if="revision" class="accent">只读版本 {{ revision }} · 不会更改当前草稿</p>
      <ComparisonSnapshot v-if="plan.planning_report?.comparison" :comparison="plan.planning_report.comparison" />
      <p v-else class="muted">此行程没有保留路线比较记录。</p>
      <div v-if="day" ref="detail" class="space-y-2 rounded-xl border p-3" tabindex="-1">
        <select class="field min-h-11" aria-label="查看历史日期" :value="position.day"
          @change="locate(Number(($event.target as HTMLSelectElement).value), null)">
          <option v-for="(d, k) in plan.days" :key="k" :value="k">第 {{ k + 1 }} 天 · {{ d.date }} · {{ d.city }}</option>
        </select>
        <p v-if="day.transfer_info">{{ day.transfer_info }}</p>
        <p v-if="day.hotel || day.overnight_zone">夜宿 · {{ day.hotel?.name || day.overnight_zone }}</p>
        <div class="flex flex-wrap gap-1">
          <button v-for="(s, j) in day.attractions" :key="j" class="chip min-h-11 max-w-full"
            :aria-pressed="j === position.stop" @click="locate(position.day, j)">{{ j + 1 }} · {{ s.name }}</button>
        </div>
        <div v-if="stop">
          <strong>{{ stop.name }} · {{ stop.visit_duration }} 分钟</strong>
          <SourceList v-if="stop.sources?.length" :sources="stop.sources" />
          <p v-else class="muted">该版本未记录地点来源。</p>
        </div>
      </div>
      <h3 class="font-semibold">全程调整记录 · {{ plan.decisions?.length ?? 0 }} 条</h3>
      <DecisionHistory :key="revision" :snapshot="snapshot" navigable @locate="locate" />
    </template>
  </section>
</template>
