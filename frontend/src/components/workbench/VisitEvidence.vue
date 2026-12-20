<script setup lang="ts">
import { computed } from 'vue'
import type { Attraction } from '@/types'
import { useTripStore } from '@/stores/trip'
import { matchingGoals } from './graphProjection'
import DecisionHistory from './DecisionHistory.vue'
import SourceList from './SourceList.vue'

const props = defineProps<{ stop: Attraction, dayIndex: number, index: number }>()
defineEmits<{ check: [], locate: [], relations: [] }>()
const trip = useTripStore()
const day = computed(() => trip.draftPlan?.days[props.dayIndex])
const goals = computed(() => matchingGoals(trip.draftPlan, props.stop))
const inbound = computed(() => props.index ? props.stop.travel_minutes : day.value?.timeline?.inbound_minutes)
</script>

<template>
  <details class="mt-3 rounded-xl bg-(--canvas) p-3 text-[13px]" @click.stop>
    <summary class="cursor-pointer font-medium">
      推荐依据与出处 · {{ stop.sources?.length ?? 0 }} 条来源
    </summary>
    <div class="mt-3 space-y-3 border-t pt-3">
      <p v-if="goals.length">名称匹配行程重点 · {{ goals.join('、') }}</p>
      <p v-if="stop.locked">该景点已锁定</p>
      <DecisionHistory :day-index="dayIndex" :visit-id="stop.visit_id || ''" />
      <div class="space-y-1">
        <strong>当前核验</strong>
        <p v-if="day?.schedule_stale">安排已变动，时间与交通待复核。</p>
        <template v-else>
          <p v-if="stop.opening_hours?.fetched_at" class="muted">营业信息查询于 {{ stop.opening_hours.fetched_at.slice(0, 16).replace('T', ' ') }}</p>
          <p v-if="index || inbound || day?.start_anchor">{{ index ? '从上一站' : '从起点' }}到达 · {{ inbound == null ? '路程待核实' : inbound + ' 分钟' }}</p>
          <p v-if="!day?.timeline" class="muted">尚无完整时间核验记录。</p>
        </template>
      </div>
      <div v-if="stop.sources?.length">
        <strong>地点资料</strong>
        <SourceList :sources="stop.sources" />
      </div>
      <p v-else class="muted text-xs">暂无外部原帖引用。可复核高德地点信息，或在攻略知识库导入笔记。</p>
      <div class="flex flex-wrap gap-2">
        <button class="chip min-h-11" @click="$emit('relations')">查看关系</button>
        <button class="chip min-h-11" @click="$emit('locate')">地图定位</button>
        <button class="secondary" :disabled="trip.busy || !trip.planId" @click="$emit('check')">复核当天安排</button>
      </div>
    </div>
  </details>
</template>
