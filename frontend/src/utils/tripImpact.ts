import type { DayPlan, DecisionRecord, TripPlan } from '@/types'

function hotel(day?: DayPlan) {
  const stay = day?.hotel
  return [stay?.name, stay?.location?.longitude, stay?.location?.latitude, stay?.poi_id || '']
}

// Compare scheduling inputs only. New check timestamps, notes and ticket prices don't change a route.
function timingInputs(day: DayPlan) {
  return JSON.stringify([
    day.start_time || '09:00', day.start_anchor || '', day.end_anchor || '', day.overnight_zone || '',
    day.start_source, day.end_source,
    day.transportation, day.wait_before ?? {}, day.meals.map(m => m.type),
    day.attractions.map(a => [a.name, a.location.longitude, a.location.latitude, a.visit_duration]),
  ])
}

export function affectedDays(saved?: TripPlan, draft?: TripPlan | null) {
  if (!saved || !draft) return []
  const changes = draft.days.map((day, i) => {
    const old = saved.days[i]
    return !!old && JSON.stringify(hotel(old)) !== JSON.stringify(hotel(day))
  })
  return draft.days.flatMap((day, i) => {
    const old = saved.days[i]
    if (!old) return []
    const following = !!changes[i - 1]
    const overnight = changes[i]
    const changed = timingInputs(old) !== timingInputs(day)
    const stale = !!day.schedule_stale
    if (!following && !overnight && !changed && !(stale && !old.schedule_stale)) return []
    const messages: string[] = []
    const previous = draft.days[i - 1]
    if (following) {
      const independent = day.start_anchor && day.start_anchor !== previous?.overnight_zone &&
        day.start_anchor !== previous?.hotel?.name
      messages.push(independent ? '保留独立起点「' + day.start_anchor + '」' : '前晚住宿变更，核对早间接驳')
    }
    if (overnight) messages.push((old.hotel?.name || '未指定酒店') + ' → ' + (day.hotel?.name || '未指定酒店'))
    if (!messages.length) messages.push('当日安排已调整')
    return [{ index: i, old, day, stale, messages, following, overnight }]
  })
}

export function visitPositions(plan: TripPlan) {
  const visits = new Map<string, { day: number, index: number, name: string }>()
  plan.days.forEach((d, day) => d.attractions.forEach((a, index) => {
    if (a.visit_id) visits.set(a.visit_id, { day, index, name: a.name })
  }))
  return visits
}

export function decisionStatus(record: DecisionRecord, plan: TripPlan, visits = visitPositions(plan)) {
  if (record.visit_ids.some(id => !visits.has(id))) return '原景点已替换或移除'
  if (record.day_indices.some(i => plan.days[i]?.schedule_stale)) return '安排变动，待复核'
  const changed = record.day_indices.some((i, j) => {
    const day = plan.days[i]
    if (!day) return true
    const stay = (d?: DayPlan) => d?.hotel ? hotel(d).slice(0, 3) : null
    // Mirror services.decisions._basis. Never infer applicability by parsing display text.
    const basis = [day.date, day.start_time, day.start_anchor || '', day.end_anchor || '', day.transportation,
      stay(plan.days[i - 1]), stay(day),
      day.attractions.map((a, k) => [a.visit_id, a.name, a.location.longitude, a.location.latitude,
        a.visit_duration, day.wait_before?.[k] ?? 0]), day.meals.map(m => m.type)]
    return JSON.stringify(record.basis?.[j]) !== JSON.stringify(basis)
  })
  return changed ? '安排已变更，仅供回顾' : '与当前安排一致'
}
