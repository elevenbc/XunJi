<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useTripStore } from '@/stores/trip'
import { errorMessage } from '@/services/errors'
import { warningKind, warningLabels } from '@/utils/tripWarnings'
import { localLegs, matchingGoals } from './graphProjection'
import DecisionHistory from './DecisionHistory.vue'
import SourceList from './SourceList.vue'

defineEmits<{ timeline: [] }>()
const trip = useTripStore()
const day = computed(() => trip.currentDay)
const i = computed(() => trip.selectedDayIndex)
const focus = computed(() => trip.selectedAttractionKey ? Number(trip.selectedAttractionKey.split(':')[1]) : null)
const stop = computed(() => focus.value == null ? null : day.value?.attractions[focus.value])
const goals = computed(() => stop.value ? matchingGoals(trip.draftPlan, stop.value) : [])
const legs = computed(() => {
  const plan = trip.draftPlan
  if (!plan) return []
  return localLegs(plan, i.value, focus.value).map(leg => {
    const d = plan.days[leg.day]
    // Only the connected visit and day-level checks, never an unrelated stop on that date.
    const nearby = leg.day === i.value ? [] : (d.warnings ?? [])
      .filter(w => w.attraction_index == null || w.attraction_index === leg.start || w.attraction_index === leg.end)
      .map(w => ({ ...w, kind: warningKind(w.code) }))
      .filter(w => w.kind !== 'notice')
    return { ...leg, nearby }
  })
})
const warnings = computed(() => (day.value?.warnings ?? [])
  .filter(w => !stop.value || w.attraction_index == null || w.attraction_index === focus.value)
  .map(w => ({ ...w, kind: warningKind(w.code) })))
const days = computed(() => [...new Set([i.value, ...legs.value.map(l => l.day)])].sort((a, b) => a - b))
const message = ref('')
watch([() => trip.draftPlan, i, focus], () => { message.value = '' }, { flush: 'sync' })

async function check() {
  const index = i.value
  const base = trip.draftPlan
  let visit = stop.value?.visit_id
  const unwatch = watch([focus, i], () => {
    if (base === trip.draftPlan) visit = stop.value?.visit_id
  }, { flush: 'sync' })
  message.value = '复核中…'
  try {
    await trip.checkImpact(days.value)
    if (index !== i.value) return
    // The store clears the selection on a new draft. Restore only a verified identity.
    const j = day.value?.attractions.findIndex(a => visit && a.visit_id === visit) ?? -1
    if (j >= 0 && !trip.selectedAttractionKey) trip.selectAttraction(index, j)
    message.value = '复核完成，结果已写入草稿。'
  } catch (error) { message.value = errorMessage(error) }
  finally { unwatch() }
}
function choose(event: Event) {
  const [d, j] = (event.target as HTMLSelectElement).value.split(':').map(Number)
  trip.selectAttraction(d, j ?? null)
}
</script>

<template>
  <section v-if="day" class="space-y-3 pb-3" aria-label="局部关系图">
    <div class="flex items-center gap-2">
      <select class="field min-h-11 flex-1" aria-label="选择关系日期" :value="i" @change="choose">
        <option v-for="(item, d) in trip.draftPlan?.days" :key="d" :value="d">第 {{ d + 1 }} 天 · {{ item.date }}</option>
      </select>
      <button class="chip min-h-11" @click="$emit('timeline')">返回时间轴</button>
    </div>
    <select class="field min-h-11" aria-label="选择关系景点" :value="trip.selectedAttractionKey ?? i" @change="choose">
      <option :value="i">全天 · {{ day.city || trip.draftPlan?.city }} · {{ day.attractions.length }} 站</option>
      <option v-for="(s, j) in day.attractions" :key="j" :value="i + ':' + j">{{ j + 1 }} · {{ s.name }}</option>
    </select>
    <div class="rounded-xl bg-(--tint) p-3">
      <p v-if="goals.length" class="accent">行程重点 {{ goals.join('、') }} ↓ 名称匹配</p>
      <h3 class="text-base font-semibold" aria-live="polite">第 {{ i + 1 }} 天 · {{ stop?.name || day.date }}</h3>
      <div v-if="!stop && day.attractions.length" class="my-1 flex flex-wrap items-center gap-1">
        <button class="chip min-h-11 max-w-full" @click="trip.selectAttraction(i, 0)">首站 · {{ day.attractions[0].name }}</button>
        <template v-if="day.attractions.length > 1">
          <span class="muted">{{ day.attractions.length === 2 ? '→' : '⋯' }}</span>
          <button class="chip min-h-11 max-w-full" @click="trip.selectAttraction(i, day.attractions.length - 1)">
            末站 · {{ day.attractions[day.attractions.length - 1].name }}
          </button>
        </template>
      </div>
      <p v-if="day.transfer_info">{{ day.transfer_info }}</p>
      <p v-if="day.hotel || day.overnight_zone">夜宿 · {{ day.hotel?.name || day.overnight_zone }}</p>
      <p v-if="day.schedule_stale || !day.timeline" class="muted">时间与交通待复核</p>
    </div>
    <ol v-if="legs.length" class="space-y-2" aria-label="相邻路段">
      <li v-for="leg in legs" :key="leg.day + ':' + leg.start + ':' + leg.end" class="rounded-xl border px-2 pt-1">
        <button class="accent min-h-11 w-full font-medium" @click="trip.selectAttraction(leg.day, null)">
          第 {{ leg.day + 1 }} 天 · {{ leg.label }} ›
        </button>
        <div class="grid grid-cols-[1fr_auto_1fr] items-center gap-1 pb-2 text-center">
          <template v-for="(j, pos) in [leg.start, leg.end]" :key="pos">
            <span v-if="pos" class="muted text-xs">{{ leg.minutes == null ? '待核实' : leg.minutes + ' 分钟' }}
              <span class="accent block text-xl leading-4">⟶</span>
            </span>
            <span v-if="j == null" class="min-w-0">{{ pos ? leg.to : leg.from }}</span>
            <button v-else class="chip min-h-11 min-w-0 px-1"
              :aria-pressed="i === leg.day && j === focus" @click="trip.selectAttraction(leg.day, j)">
              {{ pos ? leg.to : leg.from }}
            </button>
          </template>
        </div>
        <button v-for="(w, n) in leg.nearby" :key="n" class="min-h-11 w-full border-t text-left"
          :class="w.kind === 'conflict' ? 'danger' : 'text-amber-700 dark:text-amber-300'"
          @click="trip.selectAttraction(leg.day, w.attraction_index ?? null)">
          {{ w.attraction_index == null ? '当天' : '第 ' + (w.attraction_index + 1) + ' 站' }}
          · {{ warningLabels[w.kind] }} · {{ w.message }} ›
        </button>
      </li>
    </ol>
    <p v-else class="muted">暂无相邻接驳记录。</p>
    <div class="space-y-2 border-l-2 border-teal-600/40 pl-3">
      <p v-for="(w, k) in warnings" :key="k">
        <strong :class="{ danger: w.kind === 'conflict', 'text-amber-700 dark:text-amber-300': w.kind === 'unknown' }">
          ↳ {{ warningLabels[w.kind] }}
        </strong>
        <button v-if="w.attraction_index != null && day.attractions[w.attraction_index]" class="accent min-h-10 underline"
          @click="trip.selectAttraction(i, w.attraction_index)">{{ day.attractions[w.attraction_index].name }}</button>
        <span v-else> · 当天</span> · {{ w.message }}
      </p>
      <template v-if="stop">
        <p>↳ 地点来源 · {{ stop.sources?.length ?? 0 }} 条</p>
        <SourceList v-if="stop.sources?.length" :sources="stop.sources" />
      </template>
      <p>↳ 已执行的调整</p>
      <DecisionHistory :day-index="i" :visit-id="stop ? stop.visit_id || '' : undefined" navigable
        @locate="trip.selectAttraction" />
    </div>
    <button class="secondary min-h-11 w-full" :disabled="trip.busy || !trip.planId" @click="check">
      复核第 {{ days.map(d => d + 1).join('、') }} 天
    </button>
    <p v-if="message" role="status">{{ message }}</p>
  </section>
</template>
