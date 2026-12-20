<script setup lang="ts">
import { computed } from 'vue'
import type { PlanningReport } from '@/types'
import ComparisonSnapshot from './ComparisonSnapshot.vue'

const props = defineProps<{ report: PlanningReport }>()
const stages = [
  { role: '检索专家', keys: ['collect', 'graph_rag', 'grounded_recall', 'memory'] },
  { role: '路线专家', keys: ['skeleton', 'geo_verify', 'route_optimize'] },
  { role: '日程专家', keys: ['draft', 'parse', 'budget'] },
  { role: '审核专家', keys: ['critic', 'feasibility'] },
]
const timings = computed(() => stages
  .filter(item => item.keys.some(key => key in props.report.stage_ms))
  .map(item => ({
    role: item.role,
    ms: item.keys.reduce((sum, key) => sum + (props.report.stage_ms[key] ?? 0), 0),
  })))
const duration = (ms: number) => ms < 1000 ? ms + ' ms' : (ms / 1000).toFixed(1) + ' 秒'
</script>

<template>
  <details class="panel mb-4 text-[13px]">
    <summary class="cursor-pointer font-medium">
      生成记录 · {{ report.selected_route || '单路线' }} · {{ duration(report.elapsed_ms) }}
    </summary>
    <div class="mt-3 space-y-3 border-t pt-3">
      <ComparisonSnapshot v-if="report.comparison" :comparison="report.comparison" />
      <div v-for="item in timings" :key="item.role" class="flex items-center gap-3">
        <span>{{ item.role }}</span>
        <div class="h-1.5 flex-1 overflow-hidden rounded-full bg-(--line)">
          <div class="h-full bg-teal-600" :style="{ width: (100 * item.ms / Math.max(1, report.elapsed_ms)) + '%' }" />
        </div>
        <span class="w-16 text-right tabular-nums">{{ duration(item.ms) }}</span>
      </div>
      <p>图谱命中 {{ report.graph_hits }} 个地点 · 补查 {{ report.gap_queries }} 项，找到 {{ report.gap_hits }} 项</p>
      <p>本路线核验 {{ report.verified_legs }} 段车程，尝试修复 {{ report.review_attempts }} 次，采纳 {{ report.review_accepted }} 次</p>
      <p class="muted">已完成的规划步骤共调用模型 {{ report.llm_calls }} 次
        <template v-if="report.comparison_tokens || report.tokens"> · {{ report.comparison_tokens || report.tokens }} tokens</template>
        <template v-if="report.comparison_ms"> · 其中备选耗时 {{ duration(report.comparison_ms) }}</template>
      </p>
    </div>
  </details>
</template>
