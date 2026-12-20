<script setup lang="ts">
import { computed } from 'vue'
import dayjs from 'dayjs'
import type { PlanningReport } from '@/types'

type Comparison = NonNullable<PlanningReport['comparison']>
type Option = Comparison['options'][number]
const props = defineProps<{ comparison: Comparison }>()
const names = { primary: '综合安排', alternative: '轻松优先' }
const options = computed(() => [...props.comparison.options].sort((a, b) =>
  Number(b.route_id === 'primary') - Number(a.route_id === 'primary')))
const fields: [string, (o: Option) => number | null, string][] = [
  ['确认冲突', o => o.conflicts, ''],
  ['未覆盖重点', o => o.missing.length, ''],
  ['待核实', o => o.unknown, ''],
  ['无来源景点', o => o.unsourced, ''],
  ['最忙一天', o => o.peak_minutes, ' 分钟'],
  ['直线距离', o => o.distance_km, ' km'],
]
const rows = computed(() => fields.map(([name, value, unit]) => {
  const values = options.value.map(value)
  const [a, b] = values
  const better = a == null || b == null || a === b ? -1 : a < b ? 0 : 1
  return { name, values, better, unit }
}))
const deciding = computed(() => rows.value.find(r => r.values[0] !== r.values[1]))
</script>

<template>
  <section class="space-y-2 rounded-xl bg-(--canvas) p-3 wrap-anywhere" aria-label="生成时的路线选择">
    <strong>生成时的路线选择</strong>
    <p class="muted text-xs">
      {{ dayjs.unix(comparison.compared_at).format('YYYY-MM-DD HH:mm') }} · 规则 v{{ comparison.rule_version }}
      · 当时比较，后续编辑与复核不会更新这些指标。
    </p>
    <p v-if="comparison.recommended">系统推荐{{ names[comparison.recommended] }}
      <template v-if="comparison.rule_version === 1 && deciding">
        · 首项差异为{{ deciding.name }}{{ deciding.values.includes(null) ? '（已知优先）' : '' }}
      </template>
    </p>
    <p v-else>两条路线指标持平</p>
    <p class="accent font-semibold">你选择了{{ names[comparison.selected] }}</p>
    <table class="w-full table-fixed text-center text-xs leading-relaxed tabular-nums">
      <thead><tr>
        <th class="py-2 text-left">指标</th>
        <th v-for="o in options" :key="o.route_id">{{ names[o.route_id] }}</th>
      </tr></thead>
      <tbody>
        <tr v-for="(row, i) in rows" :key="row.name" class="border-t">
          <th class="py-2 text-left font-normal">{{ row.name }}</th>
          <td v-for="(value, k) in row.values" :key="k" :class="{ 'accent font-bold': row.better === k }">
            {{ value == null ? '待核实' : value + row.unit }}
            <span v-if="i === 1 && options[k].missing.length" class="block">{{ options[k].missing.join('、') }}</span>
          </td>
        </tr>
      </tbody>
    </table>
    <p v-if="comparison.rule_version === 1" class="muted text-xs">
      从上至下逐项比较，数值小者优先，同值再看下一项。最忙一天缺少车程时，优先采用时长已知的路线。
    </p>
  </section>
</template>
