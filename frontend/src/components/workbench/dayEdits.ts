import { allowsEmptyDay } from '@/utils/tripDetails'
import { clonePlan, useTripStore } from '@/stores/trip'
import type { DayPlan, KnowledgeGraphData, TripPlan } from '@/types'

export type DayEdit =
  | { type: 'start'; value: string }
  | { type: 'lock' | 'delete'; index: number }
  | { type: 'move'; index: number; to: number }
  | { type: 'duration' | 'price'; index: number; value: number }

function updateTickets(plan: TripPlan) {
  const budget = plan.budget
  if (!budget) return
  const tickets = plan.days.flatMap(d => d.attractions).reduce((sum, a) => sum + (a.ticket_price ?? 0), 0)
  budget.total = Number((budget.total - budget.total_attractions + tickets).toFixed(2))
  budget.total_attractions = Number(tickets.toFixed(2))
}

function invalidateSchedule(day: DayPlan, changedOrder: boolean) {
  day.schedule_stale = true
  day.warnings = []
  for (const stop of day.attractions) {
    stop.estimated_arrival = stop.estimated_departure = null
    if (changedOrder) {
      stop.travel_minutes = null
      stop.travel_source = 'unknown'
    }
  }
}

// Keep stable graph IDs (including links to shared evidence) until the next server check.
function updateGraph(graph: KnowledgeGraphData, plan: TripPlan, dayIndex: number, order: number[]) {
  const day = plan.days[dayIndex]
  const stops: string[] = []
  const removed = new Set<string>()
  const sources = new Set<string>()
  for (const node of graph.nodes) {
    if (node.node_type === 'budget' && plan.budget) {
      if (node.id === 'budget_total') node.name = '总预算 ¥' + plan.budget.total
      if (node.id === 'budget_budget_attraction') node.name = '景点门票 ¥' + plan.budget.total_attractions
    }
    if (node.day_index !== dayIndex) continue
    if (node.node_type === 'risk' && day.schedule_stale) removed.add(node.id)
    if (node.node_type !== 'attraction' || node.attraction_index == null) continue
    const index = order.indexOf(node.attraction_index)
    if (index < 0) {
      removed.add(node.id)
      continue
    }
    const stop = day.attractions[index]
    stops[index] = node.id
    node.attraction_index = index
    node.value = [stop.address, stop.visit_duration + ' 分钟', '门票 ¥' + (stop.ticket_price ?? 0)].filter(Boolean).join(' · ')
    if (day.schedule_stale) {
      node.has_warning = false
      node.warnings = []
      if (node.itemStyle) node.itemStyle = { color: node.itemStyle.color }
    }
  }
  graph.edges = graph.edges.filter(edge => {
    if (edge.edge_type === 'evidence' && removed.has(edge.source)) sources.add(edge.target)
    return !removed.has(edge.source) && !removed.has(edge.target) &&
      !(edge.edge_type === 'route' && stops.includes(edge.source))
  })
  for (const edge of graph.edges) sources.delete(edge.target)
  graph.nodes = graph.nodes.filter(n => !removed.has(n.id) && !sources.has(n.id))
  stops.forEach((target, i) => {
    if (!stops[i - 1]) return
    graph.edges.push({ source: stops[i - 1], target, edge_type: 'route',
      travel_minutes: day.attractions[i].travel_minutes, label: '下一站' })
  })
}

export function editDay(trip: ReturnType<typeof useTripStore>, edit: DayEdit) {
  if (trip.busy || !trip.draftPlan || !trip.currentDay) return
  const dayIndex = trip.selectedDayIndex
  const plan = clonePlan(trip.draftPlan)
  const day = plan.days[dayIndex]
  const list = day.attractions
  const original = [...list]
  let selected: number | null = null
  if (edit.type === 'start') {
    if (!edit.value || edit.value === (day.start_time || '09:00')) return
    day.start_time = edit.value
  } else {
    const stop = list[edit.index]
    if (!stop) return
    selected = edit.index
    switch (edit.type) {
      case 'lock':
        stop.locked = !stop.locked
        break
      case 'move':
        if (edit.to === edit.index || !list[edit.to]) return
        list.splice(edit.to, 0, ...list.splice(edit.index, 1))
        selected = edit.to
        break
      case 'delete':
        if (list.length <= 1 && !allowsEmptyDay(day)) return
        list.splice(edit.index, 1)
        selected = list.length ? Math.min(edit.index, list.length - 1) : null
        break
      case 'price':
        if (!Number.isFinite(edit.value) || edit.value < 0) return
        if (stop.ticket_price === edit.value && stop.ticket_price_source === 'manual') return
        stop.ticket_price = edit.value
        stop.ticket_price_source = 'manual'
        break
      case 'duration':
        if (!Number.isInteger(edit.value) || edit.value < 1 || edit.value > 1440) return
        if (stop.visit_duration === edit.value) return
        stop.visit_duration = edit.value
    }
  }
  if (edit.type === 'price' || edit.type === 'delete') updateTickets(plan)
  if (edit.type !== 'lock' && edit.type !== 'price') {
    invalidateSchedule(day, edit.type === 'move' || edit.type === 'delete')
  }
  let graph = trip.graphData
  if (graph && edit.type !== 'lock') {
    graph = clonePlan(graph)
    updateGraph(graph, plan, dayIndex, list.map(a => original.indexOf(a)))
  }
  trip.mutateDraft(plan, graph)
  trip.selectAttraction(dayIndex, selected)
}
