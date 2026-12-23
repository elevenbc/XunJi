import type { Attraction, DayPlan, TripPlan } from '@/types'
import { groupWarnings } from '@/utils/tripWarnings'
import { domesticPosition } from '@/utils/tripDetails'

export type GraphMode = 'overview' | 'local' | 'history' | 'full'

export function matchingGoals(plan: TripPlan | null, stop: Attraction) {
  const brief = plan?.planning_brief
  const names = [stop.name, stop.name_zh || '']
  return [...new Set([brief?.priority_spots, brief?.requested_spots]
    .flatMap(list => Array.isArray(list) ? list : [])
    .filter(term => typeof term === 'string' && term.trim() && names.some(name => name.includes(term))))]
}

// Mirror domestic_trip_service.check_day. A named station takes precedence over lodging.
function anchor(label?: string | null, stay?: DayPlan) {
  const hotel = stay?.hotel?.name
  const independent = !!label && label !== stay?.overnight_zone && label !== hotel
  const point = stay?.hotel?.location
  const located = point && domesticPosition(point.longitude, point.latitude)
  const name = located && hotel ? hotel : label || stay?.overnight_zone || hotel
  return { name: independent ? label : name, independent }
}

function endpoints(plan: TripPlan, i: number) {
  const day = plan.days[i]
  const timeline = !day.schedule_stale ? day.timeline : null
  if (timeline?.origin && timeline.destination) {
    const resolved = (ep: typeof timeline.origin) => ({
      name: ep?.poi_name || ep?.display_name, independent: ep?.reason !== 'selected_hotel',
    })
    return { from: resolved(timeline.origin), to: resolved(timeline.destination) }
  }
  return {
    from: anchor(day.start_anchor, plan.days[i - 1]),
    to: anchor(day.end_anchor, day),
  }
}

export function overviewRows(plan: TripPlan, selection?: string | null) {
  const [selectedDay, selectedStop] = selection?.split(':').map(Number) ?? []
  return plan.days.map((day, i) => {
    const { from, to } = endpoints(plan, i)
    const stops = day.attractions
    const focus = selectedDay === i && selectedStop > 0 && selectedStop < stops.length - 1
      ? selectedStop : stops.findIndex((s, j) => j > 0 && (s.locked || matchingGoals(plan, s).length))
    const indices = [...new Set([0, focus, stops.length - 1])].filter(j => !!stops[j])
    const warnings = groupWarnings(day.warnings)
    const transfer = day.is_transfer_day || day.day_type === 'transfer'
    return {
      i, date: day.date, city: day.city || plan.city, overnight: day.hotel?.name || day.overnight_zone,
      transfer: day.transfer_info || (transfer ? (from.name || '起点待确认') + ' → ' + (to.name || '终点待确认') : ''),
      stops: indices.map(j => ({ j, name: stops[j].name })), count: stops.length,
      conflict: warnings.conflict.length, unknown: warnings.unknown.length, stale: day.schedule_stale,
    }
  })
}

export interface Leg {
  day: number
  label: string
  from: string
  to: string
  start: number | null
  end: number | null
  minutes: number | null
}

// Only incident legs plus the other side of an overnight boundary. No inferred links
// between a station and a hotel, or between stops omitted from the overview.
export function localLegs(plan: TripPlan, index: number, focus: number | null) {
  const day = plan.days[index]
  const legs: Leg[] = []
  if (!day || (focus != null && !day.attractions[focus])) return legs

  function boundary(i: number, side: 'start' | 'end') {
    const d = plan.days[i]
    if (!d) return
    const { from, to } = endpoints(plan, i)
    const last = d.attractions.length - 1
    const direct = last < 0
    const first = side === 'start'
    if (direct && !(d.is_transfer_day || d.day_type === 'transfer' || d.start_anchor || d.end_anchor || d.transfer_info)) return
    if (!direct && !(first ? from.name : to.name) && !d.is_transfer_day) return
    const start = first || direct ? null : last
    const end = !first || direct ? null : 0
    const minutes = first || direct ? d.timeline?.inbound_minutes : d.timeline?.outbound_minutes
    const labels = [direct ? '直接转场' : first ? '出发接驳' : '返程接驳']
    if (start == null && from.independent && i > 0) labels.push('独立起点')
    if (end == null && to.independent && d.hotel) labels.push('独立终点')
    const incomplete = (start == null && !from.name) || (end == null && !to.name)
    legs.push({
      day: i, start, end,
      label: labels.join(' · '),
      from: start == null ? from.name || '起点待确认' : d.attractions[start].name,
      to: end == null ? to.name || '终点待确认' : d.attractions[end].name,
      minutes: d.schedule_stale || incomplete ? null : minutes ?? null,
    })
  }
  function between(end: number) {
    const a = day.attractions
    legs.push({ day: index, label: end === focus ? '上一站' : '下一站', start: end - 1, end,
      from: a[end - 1].name, to: a[end].name, minutes: day.schedule_stale ? null : a[end].travel_minutes ?? null })
  }
  if (focus == null || focus === 0) {
    boundary(index - 1, 'end')
    boundary(index, 'start')
  } else between(focus)
  if (focus == null || focus === day.attractions.length - 1) {
    if (day.attractions.length) boundary(index, 'end')
    boundary(index + 1, 'start')
  } else between(focus + 1)
  return legs
}
