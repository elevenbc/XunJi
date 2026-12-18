import { onMounted, onUnmounted, ref, watch } from 'vue'
import type { ECharts, EChartsOption } from 'echarts'
import { useThemeStore } from '@/stores/theme'

export function useChart(option: () => EChartsOption, setup?: (chart: ECharts) => void) {
  const container = ref<HTMLDivElement>()
  const failed = ref(false)
  const theme = useThemeStore()
  let chart: ECharts | undefined
  let observer: ResizeObserver | undefined

  function draw() {
    chart?.setOption(option(), true)
  }
  watch(() => theme.theme, draw)
  onMounted(async () => {
    try {
      const echarts = await import('echarts')
      if (!container.value) return
      chart = echarts.init(container.value)
      draw()
      setup?.(chart)
      if (typeof ResizeObserver !== 'undefined') {
        observer = new ResizeObserver(() => chart?.resize())
        observer.observe(container.value)
      }
    } catch { failed.value = true }
  })
  onUnmounted(() => {
    observer?.disconnect()
    chart?.dispose()
    chart = undefined
  })
  return { container, failed, draw, chart: () => chart }
}
