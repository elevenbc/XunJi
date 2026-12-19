<script setup lang="ts">
import { computed, watch } from 'vue'
import { CloudSun, Compass, Lightbulb, Ticket, TrainFront, Utensils, Wallet } from 'lucide-vue-next'
import { useTripStore } from '@/stores/trip'
import { budgetItems, parseTravelSuggestions } from '@/utils/tripDetails'
import { useChart } from './useChart'

const trip = useTripStore()
const plan = computed(() => trip.draftPlan)
const budget = computed(() => plan.value?.budget)
const items = computed(() => budget.value ? budgetItems(budget.value) : [])
const tradeoffs = computed(() => plan.value?.planning_brief?.tradeoffs ?? [])
const suggestions = computed(() => parseTravelSuggestions((plan.value?.overall_suggestions || '')
  .split('\n').filter(line => !tradeoffs.value.includes(line.trim())).join('\n')))
const tipStyles = {
  booking: { icon: Ticket, color: 'bg-rose-50 text-rose-700 dark:bg-rose-950/60 dark:text-rose-300' },
  transport: { icon: TrainFront, color: 'bg-sky-50 text-sky-700 dark:bg-sky-950/60 dark:text-sky-300' },
  dining_stay: { icon: Utensils, color: 'bg-amber-50 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300' },
  weather_gear: { icon: CloudSun, color: 'bg-indigo-50 text-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-300' },
  tips: { icon: Lightbulb, color: 'bg-(--tint) text-(--accent)' },
}
const { container, failed, draw } = useChart(() => ({
  tooltip: { trigger: 'item', renderMode: 'richText', formatter: '{b} · ¥{c} ({d}%)', confine: true },
  series: [{
    type: 'pie', radius: ['57%', '86%'], label: { show: false }, padAngle: 2,
    data: items.value.map(({ name, value, color }) => ({ name, value, itemStyle: { color, borderRadius: 4 } })),
  }],
}))
watch(items, draw)
</script>

<template>
  <section v-if="plan" class="h-full space-y-6 overflow-y-auto overscroll-contain pr-1 pb-3">
    <div>
      <h2 class="heading mb-3"><Wallet />行程预算</h2>
      <div v-if="budget" class="grid gap-3 xl:grid-cols-[2fr_3fr]">
        <div class="relative h-48 min-h-48">
          <div ref="container" class="h-full w-full" style="width: 100%; height: 100%" aria-label="预算占比" />
          <div class="pointer-events-none absolute inset-0 grid place-content-center text-center">
            <span class="muted text-xs">总预算</span>
            <strong class="text-lg accent">¥{{ budget.total }}</strong>
            <span v-if="failed" class="muted text-xs">图表加载失败</span>
          </div>
        </div>
        <div class="grid grid-cols-2 gap-2">
          <article v-for="item in items" :key="item.name" class="rounded-xl bg-(--canvas) p-3 last:col-span-2">
            <div class="flex items-center gap-2 text-xs muted">
              <span class="size-2 rounded-full" :style="{ background: item.color }"></span>{{ item.name }}
            </div>
            <strong class="text-base tabular-nums">¥{{ item.value }}</strong>
          </article>
        </div>
      </div>
      <p v-else class="muted">暂无预算明细</p>
    </div>
    <div>
      <h2 class="heading mb-3"><CloudSun />沿途天气</h2>
      <div class="grid gap-2 sm:grid-cols-2">
        <article v-for="weather in plan.weather_info" :key="weather.date + weather.city" class="space-y-2 rounded-xl border p-3">
          <div class="flex items-center justify-between">
            <strong>{{ weather.city || plan.days.find(d => d.date === weather.date)?.city || plan.city }}</strong>
            <span class="muted text-xs">{{ weather.date }}</span>
          </div>
          <p class="accent">{{ weather.day_weather }} · {{ weather.day_temp }}°C</p>
          <p class="muted text-xs">夜间 {{ weather.night_weather }} {{ weather.night_temp }}°C · {{ weather.wind_direction }}风 {{ weather.wind_power }}</p>
        </article>
      </div>
      <p v-if="!plan.weather_info.length" class="muted">暂无预报，临行前请再次确认天气。</p>
    </div>
    <div v-if="tradeoffs.length" class="rounded-xl bg-(--tint) p-4">
      <h2 class="heading mb-3"><Compass />路线取舍与说明</h2>
      <ul class="list-disc space-y-2 pl-5 text-[13px] leading-relaxed">
        <li v-for="reason in tradeoffs" :key="reason">{{ reason }}</li>
      </ul>
    </div>
    <div v-if="suggestions.length">
      <h2 class="heading mb-3"><Compass />出行建议</h2>
      <ol class="grid gap-3 xl:grid-cols-2">
        <li v-for="(tip, i) in suggestions" :key="tip.text" class="min-w-0 space-y-2 rounded-xl border p-3">
          <div class="flex items-center justify-between">
            <span class="badge" :class="tipStyles[tip.category].color">
              <component :is="tipStyles[tip.category].icon" :size="14" />{{ tip.label }}
            </span>
            <span class="muted rounded-full bg-(--canvas) px-2 py-0.5 text-xs tabular-nums">{{ String(i + 1).padStart(2, '0') }}</span>
          </div>
          <p class="text-[13px] leading-relaxed wrap-anywhere">{{ tip.text }}</p>
        </li>
      </ol>
    </div>
  </section>
</template>
