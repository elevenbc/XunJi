<script setup lang="ts">
import { Route } from 'lucide-vue-next'
import type { RouteDecision, RouteId } from '@/types'

defineProps<{ choice: RouteDecision, saving: boolean, error: string }>()
defineEmits<{ select: [id: RouteId], defer: [] }>()
</script>

<template>
  <section class="panel space-y-4" aria-live="polite" :aria-busy="saving">
    <h2 class="heading"><Route />选择要保存的路线</h2>
    <p class="muted text-sm">优先推荐冲突少、重点覆盖全、信息更完整的方案，再比较最忙一天的时长和直线距离。</p>
    <p v-if="choice.recommended === null" class="text-sm">两条路线的六项指标持平，可按偏好选择。</p>
    <div class="grid gap-3 sm:grid-cols-2">
      <article v-for="option in choice.options" :key="option.route_id"
        class="flex min-w-0 flex-col gap-4 rounded-xl border p-4"
        :class="{ 'border-teal-600 bg-(--tint)': option.route_id === choice.recommended }">
        <div class="flex flex-wrap items-center gap-2">
          <h3 class="font-semibold">{{ option.title }}</h3>
          <span v-if="option.route_id === choice.recommended" class="badge">推荐</span>
        </div>
        <div class="space-y-1 text-sm tabular-nums">
          <p>最忙一天 <strong>{{ option.peak_minutes == null ? '待核实' : option.peak_minutes + ' 分钟' }}</strong></p>
          <p>直线距离合计 {{ option.distance_km.toFixed(1) }} km</p>
          <p>有出处的景点 {{ option.sourced }} / {{ option.stops }}</p>
          <p v-if="option.budget && option.budget > 0">预估费用 ¥{{ option.budget }}</p>
          <p :class="{ danger: option.conflicts }">{{ option.conflicts }} 项冲突 · {{ option.unknown }} 项待核实</p>
          <p v-if="option.missing.length" class="danger">未覆盖重点 {{ option.missing.join('、') }}</p>
        </div>
        <ol class="flex-1 space-y-3 border-t pt-3 text-[13px] wrap-anywhere">
          <li v-for="(day, i) in option.days" :key="i">
            <strong>第 {{ i+1 }} 天 · {{ day.zone || day.city }}</strong>
            <p>{{ day.stops.join(' → ') || (day.day_type === 'rest' ? '休整' : '交通衔接') }}</p>
            <p v-if="day.overnight" class="muted">夜宿 {{ day.overnight }}</p>
          </li>
        </ol>
        <button :class="option.route_id === choice.recommended ? 'primary' : 'secondary'"
          :disabled="saving" @click="$emit('select', option.route_id)">选择{{ option.title }}</button>
      </article>
    </div>
    <p v-if="error" class="danger" role="alert">{{ error }}</p>
    <p v-if="saving">正在确认路线，必要时将重新检查开放时间和交通…</p>
    <button v-else class="secondary" @click="$emit('defer')">稍后再选</button>
  </section>
</template>
