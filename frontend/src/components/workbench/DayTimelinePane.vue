<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowDown, BedDouble, CalendarDays, CloudSun, ListChecks, Sparkles, TrainFront, Utensils } from 'lucide-vue-next'
import { useTripStore } from '@/stores/trip'
import { errorMessage } from '@/services/errors'
import { allowsEmptyDay, cityKey, extractFocusTerms, matchesFocusTerms, mealNames, resolveDayEndpoints, sourceLink } from '@/utils/tripDetails'
import type { Attraction } from '@/types'
import AttractionCard from './AttractionCard.vue'
import SourceList from './SourceList.vue'
import { editDay } from './dayEdits'

const props = defineProps<{ visible: boolean }>()
defineEmits<{ 'open-settings': [] }>()
const trip = useTripStore()
const notes = computed(() => trip.draftPlan?.focus_notes?.trim())
const terms = computed(() => {
  const brief = trip.draftPlan?.planning_brief
  const terms = [brief?.priority_spots, brief?.requested_spots, brief?.activities]
    .flatMap(items => Array.isArray(items) ? items.filter(item => typeof item === 'string') : [])
  return terms.length ? terms : extractFocusTerms(notes.value)
})
const dayLabels = { sightseeing: '观光日', mixed: '转场与游览', transfer: '转场日', arrival: '抵达日', departure: '返程日', rest: '休息日' }
function isFocus(stop: Attraction) {
  return matchesFocusTerms([stop.name, stop.name_zh, stop.category, stop.address, stop.description].join(' '), terms.value)
}
const focusCount = computed(() => trip.draftPlan?.days.reduce(
  (count, d) => count + d.attractions.filter(isFocus).length, 0) ?? 0)
const day = computed(() => trip.currentDay)
const index = computed(() => trip.selectedDayIndex)
const endpoints = computed(() => trip.draftPlan && resolveDayEndpoints(trip.draftPlan, index.value))
const start = computed(() => endpoints.value?.startAnchor)
const stay = computed(() => day.value?.hotel?.name || day.value?.accommodation)
const daySources = computed(() => {
  const sources = day.value
    ? [...day.value.attractions, ...day.value.meals, day.value.hotel].flatMap(stop => stop?.sources ?? [])
    : []
  return Array.from(new Map(sources.map(source => {
    const href = sourceLink(source.url, source.kind)
    return [source.kind + ':' + (href || source.title.trim()), source]
  })).values())
})
const summary = computed(() => {
  const counts = { xhs: 0, amap: 0, note: 0 }
  for (const source of daySources.value) counts[source.kind]++
  return [
    counts.xhs && counts.xhs + ' 篇小红书笔记',
    counts.amap && counts.amap + ' 处高德核验',
    counts.note && counts.note + ' 篇导入攻略',
  ].filter(Boolean).join(' · ')
})
const forecast = computed(() => {
  const matches = trip.draftPlan?.weather_info.filter(w => w.date === day.value?.date)
  const city = day.value?.city || trip.draftPlan?.city
  return matches?.find(w => w.city === city) ?? matches?.find(w => cityKey(w.city) === cityKey(city)) ?? matches?.find(w => !w.city)
})
const panel = ref<HTMLElement>()
const instruction = ref('')
const expanded = ref(false)
const progress = ref('')
const message = ref('')
const checking = ref(false)
const allLocked = computed(() => day.value?.attractions.every(a => a.locked))
const canCheck = computed(() => !trip.busy && !!trip.planId)

function setStart(event: Event) {
  const input = event.target as HTMLInputElement
  if (!input.value) input.value = day.value?.start_time || '09:00'
  else editDay(trip, { type: 'start', value: input.value })
}

watch(index, () => {
  expanded.value = false
  instruction.value = message.value = ''
  if (panel.value) panel.value.scrollTop = 0
  panel.value?.querySelector<HTMLElement>('[aria-pressed=true]')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
}, { flush: 'post' })
watch([() => trip.selectedAttractionKey, () => props.visible], ([key, visible]) => {
  if (!key || !visible) return
  panel.value?.querySelector('[aria-current=step]')?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' })
}, { flush: 'post' })

async function run(replan: boolean) {
  if (!canCheck.value) return
  const target = index.value
  checking.value = !replan
  message.value = ''
  progress.value = replan ? '正在提交…' : '正在核对开放时间和路程…'
  try {
    if (replan) {
      await trip.replanDraftDay(target, instruction.value, event => {
        progress.value = event.message + ' · ' + event.progress + '%'
      })
      if (target === index.value) {
        instruction.value = ''
        expanded.value = false
      }
    } else await trip.checkDraftDay(target)
    message.value = 'Day ' + (target + 1) + (replan ? ' 已重规划，保存后生效' : ' 检查完成')
  } catch (error) { message.value = errorMessage(error) }
  finally { progress.value = ''; checking.value = false }
}
</script>

<template>
  <section ref="panel" aria-label="每日时间轴" class="min-h-0 min-w-0 overflow-y-auto overscroll-contain px-1 pb-6">
    <nav class="sticky top-0 z-10 flex gap-2 overflow-x-auto bg-(--canvas) py-3" aria-label="行程日期">
      <button v-for="(d, i) in trip.draftPlan?.days" :key="d.date" class="chip min-h-10"
        :aria-pressed="i === index" @click="trip.selectAttraction(i, null)">
        <strong>Day {{ i + 1 }}</strong>
        <span v-if="d.city" class="text-xs">{{ d.city }}</span>
        <TrainFront v-if="d.is_transfer_day || d.day_type === 'transfer'" :size="15" aria-label="转场日" />
        <span v-if="d.warnings?.length" class="rounded-full px-1.5 text-xs text-white"
          :class="d.warnings.some(w => w.severity === 'warning') ? 'bg-rose-600' : 'bg-amber-600'">{{ d.warnings.length }}</span>
      </button>
    </nav>

    <template v-if="day">
      <div v-if="notes" class="mb-3 space-y-1 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3">
        <div class="flex flex-wrap items-center justify-between gap-2 text-amber-900 dark:text-amber-200">
          <strong>★ 核心备注重点</strong>
          <span class="text-xs">全程匹配 {{ focusCount }} 个景点</span>
        </div>
        <p class="whitespace-pre-wrap text-[13px] wrap-anywhere">{{ notes }}</p>
      </div>
      <div v-for="notice in trip.draftPlan?.collection_notices" :key="notice" class="warning mb-3" role="status">
        {{ notice }}
        <button v-if="notice.includes('Cookie')" class="underline" @click="$emit('open-settings')">打开设置更新 Cookie</button>
      </div>
      <div class="panel mb-4 space-y-3 p-4 sm:p-5">
        <div class="flex flex-wrap items-center gap-2">
          <h2 class="heading"><CalendarDays />{{ day.date }}</h2>
          <span v-if="forecast" class="badge"><CloudSun :size="16" />{{ forecast.day_weather }} {{ forecast.night_temp }}–{{ forecast.day_temp }}°C</span>
          <span class="muted ml-auto text-xs">{{ day.is_transfer_day && (!day.day_type || day.day_type === 'sightseeing') ? '转场日' : dayLabels[day.day_type || 'sightseeing'] }} · {{ day.attractions.length }} 个景点</span>
        </div>
        <p v-if="day.zone || day.overnight_zone" class="text-[13px]">
          {{ day.city }}<span v-if="day.zone && day.zone !== day.city"> · {{ day.zone }}</span>
          <span v-if="day.overnight_zone" class="ml-2">夜宿 {{ day.overnight_zone }}</span>
        </p>
        <p v-if="day.transfer_info" class="accent">{{ day.transfer_info }}</p>
        <p v-if="day.description" class="muted text-[13px]">{{ day.description }}</p>
        <details v-if="daySources.length" :key="index" class="rounded-xl bg-(--canvas) px-3 py-2 text-xs">
          <summary class="cursor-pointer leading-6">
            <strong class="accent mr-2">当日依据汇总</strong>引用依据：{{ summary }}
          </summary>
          <SourceList :sources="daySources" />
        </details>
        <div class="flex flex-wrap items-center gap-2">
          <label class="flex items-center gap-2 text-[13px]">出发
            <input type="time" class="field w-auto px-2" :disabled="trip.busy" :value="day.start_time || '09:00'"
              @change="setStart" />
          </label>
          <button class="secondary text-[13px]" :disabled="!canCheck" @click="run(false)">
            <ListChecks :size="16" />{{ checking ? '检查中…' : '检查当天安排' }}
          </button>
          <button v-if="day.attractions.length" class="chip min-h-10" :aria-pressed="expanded" @click="expanded = !expanded">
            <Sparkles :size="15" />单日 AI 重规划
          </button>
        </div>
        <form v-if="expanded && day.attractions.length" class="space-y-2 rounded-xl bg-(--canvas) p-3" @submit.prevent="run(true)">
          <p class="muted text-xs">{{ allLocked ? '请先解锁至少一个景点。' : '保留已锁定景点的位置、酒店和餐饮。' }}</p>
          <input v-model.trim="instruction" class="field" maxlength="2000" aria-label="重规划要求" placeholder="例如，减少步行，增加博物馆" />
          <button class="primary" :disabled="!canCheck || allLocked || !instruction">开始重规划</button>
        </form>
        <p v-if="progress || message" role="status" class="accent text-[13px]">
          {{ progress || message }}
          <button v-if="/Cookie|认证失败/i.test(message)" class="underline" @click="$emit('open-settings')">打开设置更新 Cookie</button>
        </p>
        <p v-if="day.schedule_stale" class="warning">安排已变更，请重新检查当天时间和路程。</p>
        <div v-if="day.warnings?.length" class="warning space-y-1">
          <strong>当日提醒 · {{ day.warnings.length }}</strong>
          <div v-for="(w, n) in day.warnings" :key="n">
            <button v-if="w.attraction_index != null" class="text-left underline underline-offset-2"
              @click="trip.selectAttraction(index, w.attraction_index)">{{ w.message }}</button>
            <span v-else>{{ w.message }}</span>
          </div>
        </div>
      </div>

      <ol>
        <li aria-label="当日起点">
          <div class="flex items-center gap-3 rounded-xl border bg-(--surface) px-4 py-3">
            <span class="grid size-8 shrink-0 place-items-center rounded-full bg-[#059669] font-bold text-white">起</span>
            <div>
              <strong class="mr-2 text-emerald-700 tabular-nums dark:text-emerald-300">{{ day.start_time || '09:00' }} 出发</strong>
              {{ start?.label || '起点待定' }}
              <p v-if="start?.address" class="muted mt-1 text-xs">{{ start.address }}</p>
            </div>
          </div>
          <div v-if="day.attractions.length" class="muted ml-8 flex items-center gap-2 border-l border-dashed border-emerald-500 py-3 pl-4 text-xs">
            <ArrowDown :size="14" />出发前往第 1 站
          </div>
        </li>
        <li v-for="(stop, i) in day.attractions" :key="index + ':' + i + ':' + stop.name">
          <div v-if="i" class="ml-8 flex items-center gap-2 border-l border-dashed border-teal-500/60 py-3 pl-4 text-xs muted">
            <ArrowDown :size="14" />{{ stop.travel_minutes != null ? '路程 ' + stop.travel_minutes + ' 分钟' : '路程待核实' }}
          </div>
          <AttractionCard :stop="stop" :city="day.city || trip.draftPlan?.city" :index="i" :day-index="index" :count="day.attractions.length" :allow-empty="allowsEmptyDay(day)" :busy="trip.busy"
            :active="trip.selectedAttractionKey === index + ':' + i" :warnings="day.warnings" :is-focus="isFocus(stop)"
            @select="trip.selectAttraction(index, i)" @edit="editDay(trip, $event)" />
        </li>
        <li aria-label="当日终点">
          <div class="muted ml-8 flex items-center gap-2 border-l border-dashed border-indigo-400 py-3 pl-4 text-xs">
            <ArrowDown :size="14" />{{ day.attractions.length ? '结束当日游览' : day.transportation }}
          </div>
          <div class="flex items-center gap-3 rounded-xl border bg-(--surface) px-4 py-3">
            <span class="grid size-8 shrink-0 place-items-center rounded-full bg-[#4f46e5] font-bold text-white">终</span>
            <div>
              <strong class="mr-2 text-indigo-700 dark:text-indigo-300">{{ stay && !day.end_anchor ? '返程入住' : '当日结束点' }}</strong>
              {{ day.end_anchor || day.overnight_zone || stay || endpoints?.endAnchor?.label }}
              <p v-if="!day.end_anchor && day.hotel?.address" class="muted mt-1 text-xs">{{ day.hotel.address }}</p>
            </div>
          </div>
        </li>
      </ol>
      <div class="mt-4 grid gap-3 sm:grid-cols-2">
        <article class="panel space-y-2 p-4 sm:p-4">
          <h3 class="heading text-base"><BedDouble />当日住宿</h3>
          <p>{{ day.hotel?.name || day.overnight_zone || day.accommodation || (day.day_type === 'departure' ? '返程日无需住宿' : '待安排') }}</p>
          <p class="muted text-xs">{{ day.hotel?.address }} {{ day.hotel?.price_range }}</p>
        </article>
        <article class="panel space-y-2 p-4 sm:p-4">
          <h3 class="heading text-base"><Utensils />餐饮</h3>
          <p v-for="(meal, n) in day.meals" :key="n" class="text-[13px]">
            <span class="mr-2 muted">{{ mealNames[meal.type] }}</span>{{ meal.name }}
          </p>
          <p v-if="!day.meals.length" class="muted">待安排</p>
        </article>
      </div>
    </template>
  </section>
</template>
