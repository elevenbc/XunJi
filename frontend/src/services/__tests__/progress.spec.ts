import { afterEach, describe, expect, it, vi } from 'vitest'
import api, { chooseTripRoute, generateTripPlan, resumeTripPlan, getRuntimeApiBaseUrl } from '../api'
import type { TripFormData } from '@/types'

const result = { success: true, plan_id: 'abc', message: '完成' }
const task = { task_id: 'abc', plan_id: 'abc', ws_url: '/api/trip/ws/abc' }
const complete = { ...task, status: 'completed', result }
const close = vi.fn()

class Channel {
  onmessage?: (event: { data: string }) => void
  onclose?: () => void = undefined
  onerror?: () => void
  close = close
  send(data: unknown) { this.onmessage?.({ data: JSON.stringify(data) }) }
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  close.mockClear()
})

describe('trip progress', () => {
  const waiting = { ...task, status: 'waiting', stage: 'route_choice', message: '请选择',
    choice: { options: [], recommended: 'primary' } }

  it.each(['sse', 'ws', 'poll'])('pauses %s for selection without submitting another plan', async channel => {
    const transport = class extends Channel {
      constructor() { super(); queueMicrotask(() => this.send(waiting)) }
    }
    vi.stubGlobal('EventSource', channel === 'sse' ? transport : undefined)
    vi.stubGlobal('WebSocket', channel === 'ws' ? transport : undefined)
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: waiting })
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: result })
    await expect(resumeTripPlan('abc')).resolves.toMatchObject({ choice: waiting.choice, plan_id: 'abc' })
    expect(get).toHaveBeenCalledTimes(channel === 'poll' ? 1 : 0)
    expect(close).toHaveBeenCalledTimes(channel === 'poll' ? 0 : 1)
    expect(post).not.toHaveBeenCalled()
    await expect(chooseTripRoute('abc', 'alternative')).resolves.toEqual(result)
    expect(post).toHaveBeenCalledWith('/api/trip/tasks/abc/choice', { route_id: 'alternative' }, expect.anything())
  })

  it('submits once, streams the initial task and releases the connection after completion', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: task })
    const created = vi.fn()
    const progress = vi.fn()
    vi.stubGlobal('EventSource', class extends Channel {
      constructor(url: string) {
        super()
        created(url)
        queueMicrotask(() => {
          this.send({ status: 'processing', progress: 45 })
          this.send(complete)
          this.onerror?.()
        })
      }
    })
    const form: TripFormData = {
      city: '北京', start_date: '2026-06-01', end_date: '2026-06-01', travel_days: 1,
      transportation: '步行', accommodation: '酒店', preferences: [], free_text_input: '',
    }
    await expect(generateTripPlan(form, { onTaskEvent: progress })).resolves.toEqual(result)
    expect(post).toHaveBeenCalledTimes(1)
    expect(created).toHaveBeenCalledWith(getRuntimeApiBaseUrl() + '/api/trip/stream/abc')
    expect(progress).toHaveBeenCalledTimes(2)
    expect(close).toHaveBeenCalledTimes(1)
  })

  it('continues via WebSocket after a partial SSE stream fails', async () => {
    vi.stubGlobal('EventSource', class extends Channel {
      constructor() {
        super()
        queueMicrotask(() => { this.send({ status: 'processing' }); this.onerror?.() })
      }
    })
    vi.stubGlobal('WebSocket', class extends Channel {
      constructor() { super(); queueMicrotask(() => this.send(complete)) }
    })
    await expect(resumeTripPlan('abc')).resolves.toEqual(result)
    expect(close).toHaveBeenCalledTimes(2)
  })

  it('polls the original task when both channels are unavailable', async () => {
    vi.stubGlobal('EventSource', undefined)
    vi.stubGlobal('WebSocket', undefined)
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: complete })
    await expect(resumeTripPlan('abc')).resolves.toEqual(result)
    expect(get).toHaveBeenCalledWith('/api/trip/status/abc', expect.anything())
  })

  it('treats a failed task as terminal', async () => {
    vi.stubGlobal('EventSource', class extends Channel {
      constructor() { super(); queueMicrotask(() => this.send({ status: 'failed', error: '规划失败' })) }
    })
    const socket = vi.fn()
    vi.stubGlobal('WebSocket', socket)
    await expect(resumeTripPlan('abc')).rejects.toThrow('规划失败')
    expect(socket).not.toHaveBeenCalled()
  })

  it('releases a subscription on navigation without falling back', async () => {
    vi.stubGlobal('EventSource', Channel)
    const control = new AbortController()
    const promise = resumeTripPlan('abc', { signal: control.signal })
    control.abort()
    await expect(promise).rejects.toMatchObject({ name: 'AbortError' })
    expect(close).toHaveBeenCalledOnce()
  })
})
