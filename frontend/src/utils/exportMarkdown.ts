import type { TripPlan } from '@/types'
import { budgetItems, cityRoute, mealNames, visitTime } from './tripDetails'

// Treat notes, AI suggestions and place names as text even in HTML-enabled readers.
function plain(value: string) {
  return value.replace(/\s+/g, ' ').trim().replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/([\\`*_\[\]~|])/g, '\\$1')
}

export function formatTripAsMarkdown(plan: TripPlan): string {
  const lines = [
    '# ' + plain(cityRoute(plan)) + ' · 旅行计划', '',
    plan.start_date + ' 至 ' + plan.end_date + ' · 共 ' + plan.days.length + ' 天', '',
  ]
  plan.days.forEach((day, d) => {
    lines.push('## Day ' + (d + 1) + ' · ' + day.date + ' · ' + plain(day.city || plan.city), '',
      '**出发时间** ' + (day.timeline ? plain(day.timeline.suggested_departure || '待定') : day.start_time || '09:00') +
      ' · ' + plain(day.transportation), '')
    if (day.timeline && !day.schedule_stale) {
      const info = day.timeline
      lines.push('预计结束 ' + plain(info.estimated_finish || '待定') + ' · 交通 ' +
        (info.travel_minutes == null ? '待核实' : info.travel_minutes + ' 分钟') + ' · 预留 ' + info.break_minutes + ' 分钟', '')
    }
    if (day.transfer_info) lines.push('转场 · ' + plain(day.transfer_info), '')
    if (day.description) lines.push(plain(day.description), '')
    if (day.schedule_stale) lines.push('> 安排已变更，时间和路程待核实。', '')
    day.attractions.forEach((stop, i) => {
      if (i) lines.push(stop.travel_minutes == null ? '↓ 路程待核实' : '↓ 路程 ' + stop.travel_minutes + ' 分钟', '')
      lines.push('### ' + (i + 1) + '. ' + plain(stop.name), '',
        '- ' + (visitTime(stop) || '时间待核实') + ' · 游览 ' + stop.visit_duration + ' 分钟' +
        (stop.ticket_price != null ? ' · 门票 ¥' + stop.ticket_price : ''),
        '- ' + plain(stop.opening_hours?.weekly_text || '开放时间待核实'))
      if (stop.address) lines.push('- ' + plain(stop.address))
      if (stop.reservation_required || stop.reservation_tips) {
        lines.push('- **' + (stop.reservation_required ? '需预约' : '预约提示') + '** ' + plain(stop.reservation_tips || '请提前确认'))
      }
      lines.push('')
    })
    for (const w of day.warnings ?? []) {
      const name = w.attraction_index != null && day.attractions[w.attraction_index]?.name
      lines.push('> **提醒** ' + (name ? plain(name) + ' · ' : '') + plain(w.message), '')
    }
    lines.push('**住宿** ' + plain(day.hotel?.name || day.accommodation || '待定') +
      (day.hotel?.address ? ' · ' + plain(day.hotel.address) : ''), '')
    for (const meal of day.meals) lines.push('- ' + mealNames[meal.type] + ' · ' + plain(meal.name))
    lines.push('')
  })
  if (plan.budget) {
    lines.push('## 预算明细', '', '**总预算 ¥' + plan.budget.total + '**', '')
    for (const item of budgetItems(plan.budget)) lines.push('- ' + item.name + ' ¥' + item.value)
    lines.push('')
  }
  if (plan.overall_suggestions) lines.push('## 出行建议', '', plain(plan.overall_suggestions), '')
  return lines.join('\n')
}

export function downloadMarkdown(filename: string, content: string) {
  const url = URL.createObjectURL(new Blob([content], { type: 'text/markdown;charset=utf-8' }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename.replace(/[\\/:*?"<>|]/g, '-').replace(/(\.md)?$/i, '.md')
  document.body.append(anchor)
  anchor.click()
  anchor.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
