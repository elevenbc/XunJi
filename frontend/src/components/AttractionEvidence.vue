<template>
  <div class="evidence">
    <p v-if="!stale && attraction.estimated_arrival"><strong>预计游览：</strong>{{ attraction.estimated_arrival }}–{{ attraction.estimated_departure }}</p>
    <p v-if="!stale && attraction.travel_minutes != null">上一景点至此：约 {{ attraction.travel_minutes }} 分钟（高德地图估时）</p>
    <p v-if="attraction.opening_hours?.weekly_text"><strong>常规开放：</strong>{{ attraction.opening_hours.weekly_text }}</p>
    <p v-else>常规开放时间：待核实</p>
    <p v-if="attraction.opening_hours?.today_text"><strong>查询当日开放：</strong>{{ attraction.opening_hours.today_text }} <span class="muted">（不代表出游当天）</span></p>
    <p>门票：{{ attraction.ticket_price_source === 'manual' ? '用户填写，待核实' : '预估费用，待核实' }}</p>
    <details>
      <summary>信息来源与可信度 · {{ safeSources.length }} 条参考</summary>
      <p class="muted">推荐理由及预约提示来自游记提取或 AI 整理，未经官方核实；地图来源仅用于地点和开放时间参考。</p>
      <p v-if="!safeSources.length" class="muted">暂无可追溯出处，请在出行前查阅官方信息。</p>
      <div v-for="source in safeSources" :key="source.url" class="source-row">
        <a :href="source.url" target="_blank" rel="noopener noreferrer">{{ source.title }}</a>
        <span class="muted">{{ source.kind === 'xhs' ? '游记参考，非官方' : '地图参考，非官方公告' }} · {{ formatTime(source.fetched_at) }}</span>
      </div>
    </details>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { Attraction } from '@/types'
const props = defineProps<{ attraction: Attraction; stale: boolean }>()
const safeSources = computed(() => (props.attraction.sources || []).filter(source => {
  try {
    const url = new URL(source.url)
    return url.protocol === 'https:' && ['www.xiaohongshu.com', 'www.amap.com'].includes(url.hostname)
  } catch { return false }
}))
const formatTime = (value: string) => new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
</script>

<style scoped>
.evidence { margin-top: 14px; padding-top: 12px; border-top: 1px solid rgba(170, 195, 210, .18); color: #bdcdd6; font-size: 12px; line-height: 1.7; }
.evidence p { margin: 5px 0; }
summary { cursor: pointer; color: #b9dfeb; padding: 6px 0; }
.muted { color: #9eafb8; font-size: 12px; }
.source-row { display: flex; flex-direction: column; margin: 8px 0; }
.source-row a { color: #8cd3e6; overflow-wrap: anywhere; }
</style>
