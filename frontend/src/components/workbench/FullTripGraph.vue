<script setup lang="ts">
import { computed, watch } from 'vue'
import type { EChartsOption } from 'echarts'
import { useThemeStore } from '@/stores/theme'
import { useTripStore } from '@/stores/trip'
import type { GraphNode } from '@/types'
import { sourceNames } from '@/utils/tripDetails'
import { groupWarnings, warningColors, warningKind } from '@/utils/tripWarnings'
import { useChart } from './useChart'

const trip = useTripStore()
const theme = useThemeStore()
const nodes = computed(() => trip.graphData?.nodes ?? [])
const alerts = computed(() => groupWarnings(trip.draftPlan?.days.flatMap(d => d.warnings ?? [])))
function alertColor(node: GraphNode) {
  if (node.node_type === 'attraction') {
    const group = groupWarnings(trip.draftPlan?.days[node.day_index!]?.warnings?.filter(w => w.attraction_index === node.attraction_index))
    return group.conflict.length ? warningColors.conflict : group.unknown.length ? warningColors.unknown : undefined
  }
  if (['risk', 'unknown', 'notice'].includes(node.node_type ?? '')) {
    const legacy = trip.draftPlan?.days[node.day_index!]?.warnings?.find(w => w.message === node.value)
    return warningColors[node.warning_kind ?? warningKind(node.code ?? legacy?.code)]
  }
}
const legend = computed(() => trip.graphData?.categories.flatMap((category, index) => {
  const node = nodes.value.find(n => n.category === index)
  return node ? [{ name: category.name, color: node.itemStyle?.color || category.itemStyle?.color }] : []
}))

function tooltip(n: GraphNode) {
  return [
    n.name, n.value,
    n.source_kind && '来源 · ' + sourceNames[n.source_kind],
    n.sources_count && '参考来源 · ' + n.sources_count,
    n.reservation_required && '需预约', n.reservation_tips,
    ...(n.warnings ?? []),
  ].filter(Boolean).join('\n')
}

function option(): EChartsOption {
  const color = theme.theme === 'dark' ? '#e2e8f0' : '#334155'
  const colors = new Map(nodes.value.map(n => [n.id, alertColor(n)]))
  const links = trip.graphData?.edges.map(edge => {
    const route = edge.edge_type === 'route'
    const risk = edge.edge_type === 'warning'
    const evidence = edge.edge_type === 'evidence'
    const label = route
      ? edge.travel_minutes == null ? '路程待核实' : edge.travel_minutes + ' 分钟'
      : edge.label || edge.relation || ''
    return {
      source: edge.source, target: edge.target,
      label: { show: route, formatter: () => label, color },
      tooltip: { formatter: () => label },
      lineStyle: { color: risk ? colors.get(edge.target) : route ? '#0d9488' : '#94a3b8',
        width: route ? 3 : 1.4, opacity: route || risk ? 0.9 : 0.5, type: evidence ? 'dashed' as const : 'solid' as const },
    }
  })
  return {
    tooltip: { renderMode: 'richText', confine: true, textStyle: { width: 240 } },
    series: [{
      type: 'graph', layout: 'force', roam: true, draggable: true,
      categories: trip.graphData?.categories,
      data: nodes.value.map(n => ({
        id: n.id, name: n.name, category: n.category, symbolSize: n.symbolSize,
        symbol: n.node_type === 'source' ? 'diamond' : 'circle',
        itemStyle: {
          ...n.itemStyle,
          ...(n.node_type === 'attraction' ? { borderColor: colors.get(n.id), borderWidth: colors.get(n.id) ? 3 : 0 }
            : colors.get(n.id) ? { color: colors.get(n.id) } : {}),
        },
        tooltip: { formatter: () => tooltip(n) },
      })),
      links, force: { repulsion: 240, edgeLength: [65, 130], gravity: 0.13 },
      label: { show: true, color, position: 'right', width: 105, overflow: 'truncate', formatter: '{b}' },
      labelLayout: { hideOverlap: true },
      emphasis: { focus: 'adjacency', scale: 1.4, lineStyle: { width: 3 } },
    }],
  }
}

function highlight() {
  const instance = chart()
  if (!instance) return
  instance.dispatchAction({ type: 'downplay', seriesIndex: 0 })
  instance.dispatchAction({ type: 'hideTip' })
  const key = trip.selectedAttractionKey
  if (!key) return
  const dataIndex = nodes.value.findIndex(n => n.node_type === 'attraction' &&
    n.day_index + ':' + n.attraction_index === key)
  if (dataIndex < 0) return
  instance.dispatchAction({ type: 'highlight', seriesIndex: 0, dataIndex })
  instance.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex })
}

const { container, failed, draw, chart } = useChart(option, instance => {
  instance.on('click', event => {
    if (event.dataType !== 'node') return
    const node = nodes.value[event.dataIndex]
    if (node?.day_index != null) trip.selectAttraction(node.day_index, node.attraction_index ?? null)
  })
  highlight()
})
watch(() => trip.graphData, draw)
watch([() => trip.selectedAttractionKey, () => trip.graphData, () => theme.theme], highlight, { flush: 'post' })
</script>

<template>
  <section class="flex h-full min-h-0 flex-col gap-3">
    <div class="flex flex-wrap gap-2">
      <span class="badge">节点 {{ nodes.length }}</span>
      <span class="badge">关系 {{ trip.graphData?.edges.length ?? 0 }}</span>
      <span class="badge" :class="{ danger: alerts.conflict.length }">确认冲突 {{ alerts.conflict.length }}</span>
      <span class="badge" :class="{ 'text-amber-700 dark:text-amber-300': alerts.unknown.length }">待核实 {{ alerts.unknown.length }}</span>
      <span class="badge">建议与说明 {{ alerts.notice.length }}</span>
    </div>
    <div class="relative min-h-48 flex-1 rounded-xl bg-(--canvas)">
      <div ref="container" class="h-full w-full" style="width: 100%; height: 100%" aria-label="行程语义图谱" />
      <p v-if="!nodes.length || failed" class="absolute inset-0 grid place-items-center muted">
        {{ failed ? '图谱加载失败，请重试' : '暂无图谱，请检查当天安排后重试' }}
      </p>
    </div>
    <div class="flex flex-wrap gap-x-4 gap-y-2 text-xs muted">
      <span v-for="item in legend" :key="item.name" class="flex items-center gap-1.5">
        <span class="size-2.5 rounded-full" :style="{ background: item.color || '#94a3b8' }"></span>{{ item.name }}
      </span>
    </div>
  </section>
</template>
