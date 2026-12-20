import type { TripFormData, TripPlanResponse } from '@/types'
import { readLocal, writeLocal } from './runtime'

// Remember only opaque comparison IDs across sessions, scoped to the configured backend.
export function comparisonTasks(origin: string): string[] {
  try {
    const ids = JSON.parse(readLocal('tripstar.comparisons.' + origin))
    return Array.isArray(ids) ? ids.filter(id => typeof id === 'string' && /^[\da-f]{32}$/.test(id)) : []
  } catch { return [] }
}

export function trackComparison(origin: string, id: string, keep: boolean) {
  const ids = comparisonTasks(origin).filter(value => value !== id)
  if (keep) ids.unshift(id)
  writeLocal('tripstar.comparisons.' + origin, JSON.stringify(ids))
  return ids
}

// A blocked or full WebView cache must not turn a completed task into a second submission.
function read(key: string) {
  try { return globalThis.sessionStorage?.getItem(key) ?? '' }
  catch { return '' }
}

function write(key: string, value?: string) {
  try {
    if (value === undefined) globalThis.sessionStorage?.removeItem(key)
    else globalThis.sessionStorage?.setItem(key, value)
  } catch { /* Result can still restore the plan by its query parameter. */ }
}

export const currentPlanId = () => read('planId')
export const pendingTaskId = () => read('tripstar.activeTask')

export function pendingForm(): TripFormData | undefined {
  try { return JSON.parse(read('tripstar.activeForm')) }
  catch { return undefined }
}

export function rememberTask(id?: string, form?: TripFormData) {
  write('tripstar.activeTask', id)
  write('tripstar.activeForm', form && JSON.stringify(form))
}

export function cachedTrip(id: string): TripPlanResponse | undefined {
  if (id !== currentPlanId()) return
  try {
    const saved: TripPlanResponse | null = JSON.parse(read('tripPlanResponse') || 'null')
    if (saved?.plan_id && saved.plan_id !== id) return
    const data = saved?.data ?? JSON.parse(read('tripPlan') || 'null')
    if (!Array.isArray(data?.days) || !data.days.length) return
    return {
      success: true, message: '', plan_id: id, data,
      revision: saved?.revision ?? (Number(read('tripRevision:' + id)) || 1),
      graph_data: saved?.graph_data ?? JSON.parse(read('graphData') || 'null') ?? undefined,
    }
  } catch { return }
}

export function cacheTrip(response: TripPlanResponse, id: string) {
  write('tripPlanResponse')
  write('tripPlan')
  write('graphData')
  write('planId', id)
  write('tripRevision:' + id, String(response.revision ?? 1))
  write('tripPlan', JSON.stringify(response.data))
  write('graphData', JSON.stringify(response.graph_data))
  write('tripPlanResponse', JSON.stringify(response))
}
