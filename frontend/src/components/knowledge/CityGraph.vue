<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import * as echarts from 'echarts'
import { useThemeStore } from '@/stores/theme'
import type { CityKnowledgeGraphData } from '@/types'

const props = defineProps<{ graph: CityKnowledgeGraphData }>()
const theme = useThemeStore()
const container = ref<HTMLDivElement>()
let chart: echarts.ECharts | undefined
let observer: ResizeObserver | undefined
const stats = computed(() => {
  const s = props.graph.stats
  return { 节点: s.node_count, 景点: s.poi_count, 片区: s.zone_count, 顺路组合: s.paired_edge_count, 临近边: s.nearby_edge_count }
})

function draw() {
  const { nodes, edges, categories } = props.graph
  const color = theme.theme === 'dark' ? '#dbeafe' : '#334155'
  chart?.setOption<echarts.EChartsOption>({
    tooltip: { renderMode: 'richText', confine: true },
    legend: { data: categories.map(c => c.name), textStyle: { color }, bottom: 0, icon: 'circle' },
    series: [{
      type: 'graph', layout: 'force', roam: true, draggable: true,
      categories, data: nodes.map(({ id, name, category, symbolSize, itemStyle }) =>
        ({ id, name, category, symbolSize, itemStyle })),
      links: edges.map(({ source, target, label, weight }) => ({
        source, target, value: weight, emphasis: { label: { show: true, formatter: () => label || '', color } },
      })),
      force: { repulsion: 260, edgeLength: [70, 135], gravity: 0.12 },
      label: { show: true, color, position: 'right', formatter: '{b}', width: 112, overflow: 'truncate' },
      labelLayout: { hideOverlap: true },
      lineStyle: { color: 'source', opacity: 0.45, curveness: 0.08 },
      emphasis: { focus: 'adjacency', lineStyle: { width: 3 } },
    }],
  }, true)
}

onMounted(() => {
  if (!container.value) return
  chart = echarts.init(container.value)
  draw()
  observer = new ResizeObserver(() => chart?.resize())
  observer.observe(container.value)
})
watch([() => props.graph, () => theme.theme], draw)
onUnmounted(() => { observer?.disconnect(); chart?.dispose() })
</script>

<template>
  <div class="mt-4 flex flex-wrap gap-2">
    <span v-for="(count, label) in stats" :key="label" class="badge">{{ label }} {{ count }}</span>
  </div>
  <div ref="container" class="my-4 h-[clamp(340px,55vh,600px)] rounded-xl bg-(--canvas)" :aria-label="graph.city + '城市文旅知识图谱'" />
  <div class="flex flex-wrap items-center gap-2">
    <span class="muted text-[13px]">核心景点</span>
    <span v-for="hub in graph.stats.top_hubs" :key="hub.poi_key" class="badge">{{ hub.name }} · {{ hub.score }}</span>
  </div>
</template>
