import type { TripFormData, TripPlanResponse } from '@/types'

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

export function cacheTrip(response: TripPlanResponse, id: string) {
  rememberTask()
  write('tripPlanResponse')
  write('tripPlan')
  write('graphData')
  write('planId', id)
  write('tripRevision:' + id, String(response.revision ?? 1))
  write('tripPlan', JSON.stringify(response.data))
  write('graphData', JSON.stringify(response.graph_data))
  write('tripPlanResponse', JSON.stringify(response))
}
