<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowDown, BedDouble, CalendarDays, CloudSun, ListChecks, Sparkles, TrainFront, Utensils } from 'lucide-vue-next'
import { useTripStore } from '@/stores/trip'
import { errorMessage } from '@/services/errors'
import { groupWarnings, warningLabels } from '@/utils/tripWarnings'
import { allowsEmptyDay, cityKey, extractFocusTerms, matchesFocusTerms, mealNames, resolveDayEndpoints, sourceLink } from '@/utils/tripDetails'
import type { Attraction, Meal } from '@/types'
import AttractionCard from './AttractionCard.vue'
import PlanningSummary from './PlanningSummary.vue'
import ImpactPreview from './ImpactPreview.vue'
import DecisionHistory from './DecisionHistory.vue'
import PoiEditModal from './PoiEditModal.vue'
import SourceList from './SourceList.vue'
import { editDay, type DayEdit } from './dayEdits'

const props = defineProps<{ visible: boolean }>()
defineEmits<{ 'open-settings': [], 'locate-stop': [], graph: [mode: 'local' | 'history'] }>()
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
const groups = computed(() => trip.draftPlan?.days.map(d => groupWarnings(d.warnings)) ?? [])
const index = computed(() => trip.selectedDayIndex)
const endpoints = computed(() => trip.draftPlan && resolveDayEndpoints(trip.draftPlan, index.value))
const start = computed(() => endpoints.value?.startHotel || endpoints.value?.startAnchor)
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
const endpointForm = ref<{ start: string; end: string }>()
async function applyEndpoints() {
  if (!endpointForm.value || trip.busy) return
  editDay(trip, { type: 'endpoints', ...endpointForm.value })
  endpointForm.value = undefined
  if (canCheck.value) await run(false)
}
const progress = ref('')
const message = ref('')
const checking = ref(false)
const suggestion = ref<{ message: string; apply: () => void }>()
const statusLabels = { PASS: '时间核验通过', WARN_UNVERIFIED: '部分信息待核实', FAIL_HARD: '存在时间冲突' }
async function previewRepair() {
  const target = index.value
  suggestion.value = undefined
  message.value = ''
  progress.value = '正在核验可选的调整…'
  try {
    const result = await trip.previewRepair(target)
    if (target !== index.value) return
    if (result.apply) suggestion.value = { message: result.message, apply: result.apply }
    else message.value = result.message
  } catch (error) { message.value = errorMessage(error) }
  finally { progress.value = '' }
}
function acceptRepair() {
  try {
    suggestion.value?.apply()
    message.value = '已应用到草稿，可撤销，保存后生效。'
  } catch (error) { message.value = errorMessage(error) }
  finally { suggestion.value = undefined }
}
const allLocked = computed(() => day.value?.attractions.every(a => a.locked))
const canCheck = computed(() => !trip.busy && !!trip.planId)
const modal = ref<{ mode: 'add-stop' | 'edit-stop' | 'edit-hotel'; index?: number }>()
const mealForm = ref<{ index?: number; meal: Meal }>()

function confirm(edit: DayEdit) {
  editDay(trip, edit)
  modal.value = undefined
}

function openMeal(i?: number) {
  mealForm.value = { index: i, meal: i == null ? { type: 'lunch', name: '', estimated_cost: 0 }
    : { estimated_cost: 0, ...day.value!.meals[i] } }
}

function submitMeal() {
  if (!mealForm.value) return
  const { index: i, meal } = mealForm.value
  if (!meal.name.trim()) return
  const old = i == null ? null : day.value?.meals[i]
  if (old && (old.name !== meal.name || old.address !== meal.address)) {
    delete meal.location
    delete meal.poi_id
    meal.sources = []
  }
  editDay(trip, i == null ? { type: 'add-meal', meal } : { type: 'update-meal', index: i, meal })
}

watch(day, () => {
  endpointForm.value = undefined
  suggestion.value = undefined
  modal.value = undefined
  mealForm.value = undefined
})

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

function focusSelection() {
  const selected = panel.value?.querySelector<HTMLElement>('[aria-current=step]') ??
    panel.value?.querySelector<HTMLElement>('nav [aria-pressed=true]')
  selected?.focus?.({ preventScroll: true })
  selected?.scrollIntoView?.({ block: 'nearest' })
}
defineExpose({ focusSelection })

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
        <span v-if="d.schedule_stale" class="text-xs">待复核</span>
        <span v-if="groups[i].conflict.length" class="rounded-full bg-rose-600 px-1.5 text-xs text-white"
          title="确认冲突">{{ groups[i].conflict.length }}</span>
        <span v-if="groups[i].unknown.length" class="rounded-full bg-amber-700 px-1.5 text-xs text-white"
          title="待核实">{{ groups[i].unknown.length }}</span>
      </button>
    </nav>

    <template v-if="day">
      <ImpactPreview />
      <div v-if="notes" class="mb-3 space-y-1 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3">
        <div class="flex flex-wrap items-center justify-between gap-2 text-amber-900 dark:text-amber-200">
          <strong>★ 核心备注重点</strong>
          <span class="text-xs">全程匹配 {{ focusCount }} 个景点</span>
        </div>
        <p class="whitespace-pre-wrap text-[13px] wrap-anywhere">{{ notes }}</p>
      </div>
      <PlanningSummary v-if="trip.draftPlan?.planning_report" :report="trip.draftPlan.planning_report" />
      <div class="mb-3 flex flex-wrap gap-2">
        <button class="chip min-h-11" @click="trip.selectAttraction(index, null); $emit('graph', 'local')">查看当天关系</button>
        <button class="chip min-h-11" @click="$emit('graph', 'history')">路线比较与决策回顾</button>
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
          <label class="flex items-center gap-2 text-[13px]">{{ day.attractions.length ? '抵达首站' : '出发' }}
            <input type="time" class="field w-auto px-2" :disabled="trip.busy" :value="day.start_time || '09:00'"
              @change="setStart" />
          </label>
          <button class="primary text-[13px]" :disabled="trip.busy || day.attractions.length >= 20"
            @click="modal = { mode: 'add-stop' }">+ 添加景点</button>
          <button class="secondary text-[13px]" :disabled="!canCheck" @click="run(false)">
            <ListChecks :size="16" />{{ checking ? '检查中…' : '检查当天安排' }}
          </button>
          <button class="chip min-h-10" :disabled="trip.busy" :aria-expanded="!!endpointForm"
            @click="endpointForm = endpointForm ? undefined : {
              start: day.start_source === 'pending' ? '' : day.start_anchor || '',
              end: day.end_source === 'pending' ? '' : day.end_anchor || '' }">
            指定接驳点
          </button>
          <button v-if="day.attractions.length" class="chip min-h-10" :aria-pressed="expanded" @click="expanded = !expanded">
            <Sparkles :size="15" />单日 AI 重规划
          </button>
        </div>
        <form v-if="endpointForm" class="space-y-2 rounded-xl bg-(--canvas) p-3" @submit.prevent="applyEndpoints">
          <p class="muted text-xs">填写具体车站、航站楼或地点。留空保留原设置，确认后仅核对当天，不调用 AI。</p>
          <label v-for="side in (['start', 'end'] as const)" :key="side" class="block text-sm">
            {{ side === 'start' ? '出发地点' : '结束地点' }}
            <input v-model.trim="endpointForm[side]" class="field" :list="'hub-' + index + side"
              placeholder="尚未确定可留空" maxlength="160" />
            <datalist :id="'hub-' + index + side">
              <option v-for="place in (side === 'start' ? day.timeline?.origin : day.timeline?.destination)?.candidates"
                :key="place" :value="place" />
            </datalist>
          </label>
          <button class="chip min-h-10" :disabled="trip.busy || !endpointForm.start && !endpointForm.end">
            {{ canCheck ? '应用并核对当天' : '应用到当天' }}
          </button>
        </form>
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
        <div v-else-if="day.timeline" class="space-y-2 rounded-xl bg-(--canvas) p-3 text-[13px]">
          <strong>{{ statusLabels[day.timeline.status] }}</strong>
          <p class="muted">
            {{ day.timeline.suggested_departure || '待定' }} 出发 · {{ day.timeline.estimated_finish || '待定' }} 结束
            <span v-if="day.timeline.total_minutes != null"> · 共 {{ day.timeline.total_minutes }} 分钟</span>
          </p>
          <p class="muted">交通 {{ day.timeline.travel_minutes ?? '待核实' }}{{ day.timeline.travel_minutes != null ? ' 分钟' : '' }}
            · 预留 {{ day.timeline.break_minutes }} 分钟</p>
          <button v-if="day.timeline.status === 'FAIL_HARD' && day.attractions.length && !suggestion"
            class="secondary" :disabled="!canCheck" @click="previewRepair">查看修复建议</button>
          <div v-if="suggestion" class="space-y-2" role="status">
            <p>{{ suggestion.message }}</p>
            <p class="muted">若涉及锁定景点，确认后会移动该景点并保留锁定。</p>
            <button class="primary" :disabled="trip.busy" @click="acceptRepair">确认应用到草稿</button>
            <button class="chip" @click="suggestion = undefined">保留原安排</button>
          </div>
        </div>
        <DecisionHistory :day-index="index" />
        <template v-for="(items, kind) in groups[index]" :key="kind">
          <div v-if="items.length" class="space-y-1 text-[13px]"
            :class="kind === 'notice' ? 'muted' : kind === 'unknown' ? 'warning' : 'danger'">
            <strong>{{ warningLabels[kind] }} · {{ items.length }}</strong>
            <div v-for="(w, n) in items" :key="n">
              <button v-if="w.attraction_index != null" class="text-left underline underline-offset-2"
                @click="trip.selectAttraction(index, w.attraction_index)">{{ w.message }}</button>
              <span v-else>{{ w.message }}</span>
            </div>
          </div>
        </template>
      </div>

      <ol>
        <li aria-label="当日起点">
          <div class="flex items-center gap-3 rounded-xl border bg-(--surface) px-4 py-3">
            <span class="grid size-8 shrink-0 place-items-center rounded-full bg-[#059669] font-bold text-white">起</span>
            <div>
              <strong class="mr-2 text-emerald-700 tabular-nums dark:text-emerald-300">{{ day.timeline ? (day.timeline.suggested_departure || '待定') : day.start_time || '09:00' }} 出发</strong>
              {{ day.start_source === 'visits' ? '首站前接驳不计入' : day.timeline?.origin?.poi_name || day.timeline?.origin?.display_name || start?.label || '起点待定' }}
              <p v-if="day.timeline?.origin?.candidates.length" class="muted mt-1 text-xs">待选择 {{ day.timeline.origin.candidates.join('、') }}</p>
              <p v-if="start?.address" class="muted mt-1 text-xs">{{ start.address }}</p>
            </div>
          </div>
          <div v-if="day.attractions.length" class="muted ml-8 flex items-center gap-2 border-l border-dashed border-emerald-500 py-3 pl-4 text-xs">
            <ArrowDown :size="14" />出发前往第 1 站
            <span v-if="day.wait_before?.[0]">抵达后等候 {{ day.wait_before[0] }} 分钟再入场</span>
            <span v-if="day.timeline?.inbound_minutes">约 {{ day.timeline.inbound_minutes }} 分钟</span>
            <span v-else-if="day.timeline?.origin?.travel_status === 'pending'">接驳待核实</span>
            <span v-else-if="day.timeline?.origin?.reason === 'same_poi'">同一地点，无需接驳</span>
          </div>
        </li>
        <li v-for="(stop, i) in day.attractions" :key="stop.visit_id || index + ':' + i + ':' + stop.name">
          <div v-if="i" class="ml-8 flex items-center gap-2 border-l border-dashed border-teal-500/60 py-3 pl-4 text-xs muted">
            <ArrowDown :size="14" />{{ stop.travel_minutes != null ? '路程 ' + stop.travel_minutes + ' 分钟' : '路程待核实' }}
            <span v-if="day.wait_before?.[i]">等候 {{ day.wait_before[i] }} 分钟</span>
          </div>
          <AttractionCard :stop="stop" :city="day.city || trip.draftPlan?.city" :index="i" :day-index="index" :count="day.attractions.length" :allow-empty="allowsEmptyDay(day)" :busy="trip.busy"
            :active="trip.selectedAttractionKey === index + ':' + i" :warnings="day.warnings" :is-focus="isFocus(stop)"
            @select="trip.selectAttraction(index, i)" @edit="editDay(trip, $event)"
            @check="run(false)" @locate="trip.selectAttraction(index, i); $emit('locate-stop')"
            @relations="trip.selectAttraction(index, i); $emit('graph', 'local')"
            @edit-stop="modal = { mode: 'edit-stop', index: i }" />
        </li>
        <li class="mt-3">
          <button class="secondary accent w-full border-dashed" :disabled="trip.busy || day.attractions.length >= 20"
            @click="modal = { mode: 'add-stop' }">{{ day.attractions.length >= 20 ? '当天已达 20 站' : '+ 添加景点' }}</button>
        </li>
        <li aria-label="当日终点">
          <div class="muted ml-8 flex items-center gap-2 border-l border-dashed border-indigo-400 py-3 pl-4 text-xs">
            <ArrowDown :size="14" />{{ day.attractions.length ? '结束当日游览' : day.transportation }}
            <span v-if="day.timeline?.outbound_minutes">至终点约 {{ day.timeline.outbound_minutes }} 分钟</span>
            <span v-else-if="day.timeline?.destination?.travel_status === 'pending'">接驳待核实</span>
            <span v-else-if="day.timeline?.destination?.reason === 'same_poi'">同一地点，无需接驳</span>
          </div>
          <div class="flex items-center gap-3 rounded-xl border bg-(--surface) px-4 py-3">
            <span class="grid size-8 shrink-0 place-items-center rounded-full bg-[#4f46e5] font-bold text-white">终</span>
            <div>
              <strong class="mr-2 text-indigo-700 dark:text-indigo-300">{{ stay && !day.end_anchor ? '返程入住' : '当日结束点' }}</strong>
              {{ day.end_source === 'visits' ? '末站后接驳不计入' : day.timeline?.destination?.poi_name || day.timeline?.destination?.display_name || endpoints?.endHotel?.label || day.end_anchor || stay || day.overnight_zone || endpoints?.endAnchor?.label }}
              <p v-if="day.timeline?.destination?.candidates.length" class="muted mt-1 text-xs">待选择 {{ day.timeline.destination.candidates.join('、') }}</p>
              <p v-if="!day.end_anchor && day.hotel?.address" class="muted mt-1 text-xs">{{ day.hotel.address }}</p>
            </div>
          </div>
        </li>
      </ol>
      <div class="mt-4 grid gap-3 sm:grid-cols-2">
        <article class="panel space-y-2 p-4 sm:p-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="heading text-base"><BedDouble />当日住宿</h3>
            <button class="chip accent" :disabled="trip.busy" @click="modal = { mode: 'edit-hotel' }">更换住宿</button>
          </div>
          <p>{{ stay || day.overnight_zone || (day.day_type === 'departure' ? '返程日无需住宿' : '待安排') }}</p>
          <p v-if="day.hotel && day.accommodation && day.accommodation !== stay" class="muted text-xs">{{ day.accommodation }}</p>
          <p class="muted text-xs">{{ day.hotel?.address }} {{ day.hotel?.price_range }}</p>
          <p v-if="day.hotel?.estimated_cost || day.accommodation_cost" class="accent text-sm">¥{{ day.hotel?.estimated_cost ?? day.accommodation_cost }} / 晚</p>
        </article>
        <article class="panel space-y-2 p-4 sm:p-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="heading text-base"><Utensils />餐饮</h3>
            <button class="chip accent" :disabled="trip.busy" @click="openMeal()">+ 添加餐饮</button>
          </div>
          <div v-for="(meal, n) in day.meals" :key="n" class="flex flex-wrap items-center gap-2 text-[13px]">
            <div class="min-w-0 flex-1 wrap-anywhere">
              <span class="mr-2 muted">{{ mealNames[meal.type] }}</span>{{ meal.name }}
              <span v-if="meal.estimated_cost" class="accent"> ¥{{ meal.estimated_cost }}</span>
              <p class="muted text-xs">{{ meal.address }} {{ meal.description }}</p>
            </div>
            <button class="accent py-2" :disabled="trip.busy" @click="openMeal(n)">编辑</button>
            <button class="danger py-2" :disabled="trip.busy" @click="editDay(trip, { type: 'delete-meal', index: n })">删除餐饮</button>
          </div>
          <p v-if="!day.meals.length && !mealForm" class="muted">待安排</p>
          <form v-if="mealForm" class="space-y-2 rounded-xl bg-(--canvas) p-3 text-xs" @submit.prevent="submitMeal">
            <select v-model="mealForm.meal.type" aria-label="餐次" class="field">
              <option v-for="(label, key) in mealNames" :key="key" :value="key">{{ label }}</option>
            </select>
            <input v-model.trim="mealForm.meal.name" required class="field" aria-label="餐饮名称" placeholder="餐厅或菜品名称" />
            <input v-model.trim="mealForm.meal.address" class="field" aria-label="餐饮地址" placeholder="地址（可选）" />
            <input v-model.trim="mealForm.meal.description" class="field" aria-label="用餐说明" placeholder="用餐说明（可选）" />
            <label>预估费用（¥）<input v-model.number="mealForm.meal.estimated_cost" type="number" class="field" min="0" step="0.01" required /></label>
            <div class="flex flex-wrap gap-2">
              <button class="primary" :disabled="trip.busy || !mealForm.meal.name">确认餐饮</button>
              <button type="button" class="secondary" @click="mealForm = undefined">取消</button>
            </div>
          </form>
        </article>
      </div>
      <PoiEditModal v-if="modal" v-bind="modal" :day="day" :city="day.city || trip.draftPlan?.city || ''"
        @close="modal = undefined" @confirm="confirm" />
    </template>
  </section>
</template>
