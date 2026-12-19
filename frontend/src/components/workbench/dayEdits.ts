import { allowsEmptyDay, domesticPosition } from '@/utils/tripDetails'
import { clonePlan, useTripStore } from '@/stores/trip'
import type { Attraction, DayPlan, Hotel, Meal, TripPlan } from '@/types'
import { updateDayGraph } from './dayGraph'

export type DayEdit =
  | { type: 'start'; value: string }
  | { type: 'lock' | 'delete'; index: number }
  | { type: 'move'; index: number; to: number }
  | { type: 'duration' | 'price'; index: number; value: number }
  | { type: 'add-stop'; stop: Attraction }
  | { type: 'update-stop'; index: number; patch: Partial<Attraction> }
  | { type: 'update-hotel'; hotel: Hotel | null; accommodation: string; accommodation_cost?: number }
  | { type: 'add-meal'; meal: Meal }
  | { type: 'update-meal'; index: number; meal: Meal }
  | { type: 'delete-meal'; index: number }

const money = (n = 0) => Number.isFinite(n) && n >= 0
const sum = (items: (number | undefined)[]) =>
  items.reduce<number>((total, n) => total + Math.round((n ?? 0) * 100), 0) / 100

function updateBudget(plan: TripPlan, type: DayEdit['type']) {
  // Legacy plans can have category estimates without individual costs.
  const existing = plan.budget
  const budget = plan.budget ??= { total: 0, total_transportation: 0, total_attractions: 0, total_meals: 0, total_hotels: 0 }
  if (!existing || ['price', 'delete', 'add-stop', 'update-stop'].includes(type))
    budget.total_attractions = sum(plan.days.flatMap(d => d.attractions.map(a => a.ticket_price)))
  if (!existing || type === 'update-hotel')
    budget.total_hotels = sum(plan.days.map(d => d.hotel ? d.hotel.estimated_cost : d.accommodation_cost))
  if (!existing || type.endsWith('-meal'))
    budget.total_meals = sum(plan.days.flatMap(d => d.meals.map(m => m.estimated_cost)))
  budget.total = sum([budget.total_attractions, budget.total_hotels, budget.total_meals,
    budget.total_transportation, budget.total_inter_city_transport])
}

function invalidateSchedule(day: DayPlan, order: number[], changedRoute: boolean, corrected?: number) {
  day.schedule_stale = true
  day.warnings = (day.warnings ?? []).flatMap(w => {
    if (w.code !== 'location_outlier' || w.attraction_index == null) return []
    const index = order.indexOf(w.attraction_index)
    return index < 0 || index === corrected ? [] : [{ ...w, attraction_index: index }]
  })
  for (const stop of day.attractions) {
    stop.estimated_arrival = stop.estimated_departure = null
    if (changedRoute) {
      stop.travel_minutes = null
      stop.travel_source = 'unknown'
    }
  }
}

function validStop(stop: Attraction) {
  return stop.name.trim() && domesticPosition(stop.location.longitude, stop.location.latitude)
    && Number.isInteger(stop.visit_duration) && stop.visit_duration >= 1 && stop.visit_duration <= 1440
    && money(stop.ticket_price)
}

export function editDay(trip: ReturnType<typeof useTripStore>, edit: DayEdit) {
  if (trip.busy || !trip.draftPlan || !trip.currentDay) return
  const dayIndex = trip.selectedDayIndex
  const plan = clonePlan(trip.draftPlan)
  const day = plan.days[dayIndex]
  const list = day.attractions
  const original = [...list]
  let selected: number | null = null
  let corrected: number | undefined
  let timing = false
  let route = false
  if (edit.type === 'start') {
    if (!edit.value || edit.value === (day.start_time || '09:00')) return
    day.start_time = edit.value
    timing = true
  } else if (edit.type === 'update-hotel') {
    if (!money(edit.hotel?.estimated_cost) || !money(edit.accommodation_cost)) return
    // Explicit airport/station labels are independent of the hotel.
    const oldName = day.hotel?.name
    if (oldName) {
      const nextDay = plan.days[dayIndex + 1]
      const label = edit.hotel?.name || null
      if (day.end_anchor === oldName) day.end_anchor = label
      if (nextDay?.start_anchor === oldName) nextDay.start_anchor = label
    }
    day.hotel = edit.hotel
    day.accommodation = edit.accommodation
    day.accommodation_cost = edit.hotel ? 0 : edit.accommodation_cost ?? 0
  } else if (edit.type === 'add-meal' || edit.type === 'update-meal' || edit.type === 'delete-meal') {
    if ('meal' in edit && (!edit.meal.name.trim() || !money(edit.meal.estimated_cost))) return
    if ('index' in edit && !day.meals[edit.index]) return
    if (edit.type === 'add-meal') day.meals.push(edit.meal)
    else if (edit.type === 'update-meal') day.meals[edit.index] = edit.meal
    else day.meals.splice(edit.index, 1)
  } else if (edit.type === 'add-stop') {
    if (list.length >= 20 || !validStop(edit.stop)) return
    selected = list.push({ ...edit.stop, ticket_price_source: 'manual' }) - 1
    route = true
  } else {
    const stop = list[edit.index]
    if (!stop) return
    selected = edit.index
    switch (edit.type) {
      case 'update-stop': {
        const next = { ...stop, ...edit.patch }
        if (!validStop(next)) return
        const moved = next.name !== stop.name || next.location.longitude !== stop.location.longitude ||
          next.location.latitude !== stop.location.latitude
        route = moved || (next.poi_id ?? '') !== (stop.poi_id ?? '')
        timing = next.visit_duration !== stop.visit_duration
        if (next.ticket_price !== stop.ticket_price) next.ticket_price_source = 'manual'
        if (route) {
          if (moved) corrected = edit.index
          next.name_zh = next.name
          delete next.opening_hours
          delete next.image_url
          if (!('poi_id' in edit.patch)) next.poi_id = ''
        }
        if (route || edit.patch.sources) {
          const keep = stop.sources?.filter(s => s.kind !== 'amap') ?? []
          next.sources = [...keep, ...(edit.patch.sources ?? []).filter(s =>
            (s.kind !== 'amap' || !route || next.poi_id) &&
            !keep.some(k => k.kind === s.kind && k.url === s.url && k.title === s.title))]
        }
        Object.assign(stop, next)
        break
      }
      case 'lock':
        stop.locked = !stop.locked
        break
      case 'move':
        if (edit.to === edit.index || !list[edit.to]) return
        list.splice(edit.to, 0, ...list.splice(edit.index, 1))
        selected = edit.to
        route = true
        break
      case 'delete':
        if (list.length <= 1 && !allowsEmptyDay(day)) return
        list.splice(edit.index, 1)
        selected = list.length ? Math.min(edit.index, list.length - 1) : null
        route = true
        break
      case 'price':
        if (!money(edit.value)) return
        if (stop.ticket_price === edit.value && stop.ticket_price_source === 'manual') return
        stop.ticket_price = edit.value
        stop.ticket_price_source = 'manual'
        break
      case 'duration':
        if (!Number.isInteger(edit.value) || edit.value < 1 || edit.value > 1440) return
        if (stop.visit_duration === edit.value) return
        stop.visit_duration = edit.value
        timing = true
    }
  }
  const order = list.map(a => original.indexOf(a))
  if (timing || route) invalidateSchedule(day, order, route, corrected)
  let graph = trip.graphData
  if (edit.type !== 'lock') {
    updateBudget(plan, edit.type)
    graph = clonePlan(graph ?? { nodes: [], edges: [], categories: [] })
    updateDayGraph(graph, plan, dayIndex, order)
  }
  trip.mutateDraft(plan, graph)
  trip.selectAttraction(dayIndex, selected)
}
