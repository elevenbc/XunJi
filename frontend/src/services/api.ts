import axios from 'axios'
import type {
  BackendRuntimeSettings,
  CityKnowledgeGraphData,
  CopilotResponse,
  GuideImportRequest,
  GuideImportResponse,
  KnowledgeCityDetail,
  KnowledgeCitySummary,
  KnowledgeFilters,
  POIInfo,
  PlanRevisionSummary,
  RouteId,
  RuntimeSettings,
  TripChatRequest,
  TripChatResponse,
  TripFormData,
  TripHistoryItem,
  TripPlanResponse,
  TripPlan,
  TripTaskEvent,
  XhsCookieImportResponse,
  XhsCookieStatus,
  XhsIngestRequest,
  XhsLoginStatus,
  XhsSearchResponse,
} from '@/types'
import { i18n } from '@/i18n'
import { readLocal, writeLocal, runtimeOrigin, notifySettingsChange } from '@/platform/runtime'

const ENV_API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? ''
const ENV_AMAP_WEB_JS_KEY = import.meta.env.VITE_AMAP_WEB_JS_KEY ?? ''
const RUNTIME_API_BASE_STORAGE_KEY = 'tripstar.runtime.api_base_url'
const RUNTIME_AMAP_WEB_JS_KEY_STORAGE_KEY = 'tripstar.runtime.amap_web_js_key'
const RUNTIME_GOOGLE_MAPS_API_KEY_STORAGE_KEY = 'tripstar.runtime.google_maps_api_key'
const DEFAULT_RUNTIME_BACKEND_SETTINGS: BackendRuntimeSettings = {
  vite_amap_web_key: '',
  vite_amap_web_js_key: '',
  google_maps_api_key: '',
  google_maps_proxy: '',
  xhs_cookie: '',
  openai_api_key: '',
  openai_base_url: '',
  openai_model: '',
}

export const RUNTIME_SETTINGS_UPDATED_EVENT = 'tripstar:runtime-settings-updated'
const t = i18n.global.t

const normalizeBaseUrl = (value: string | null | undefined): string => {
  const text = String(value ?? '').trim()
  return text.replace(/\/+$/, '')
}

const normalizeText = (value: unknown): string => String(value ?? '').trim()

const resolveDefaultApiBaseUrl = (): string => {
  const fromEnv = normalizeBaseUrl(ENV_API_BASE_URL)
  if (fromEnv) return fromEnv
  return normalizeBaseUrl(runtimeOrigin()) || 'http://localhost:8000'
}

const DEFAULT_API_BASE_URL = resolveDefaultApiBaseUrl()
const DEFAULT_AMAP_WEB_JS_KEY = normalizeText(ENV_AMAP_WEB_JS_KEY)

interface SubmitTripPlanResponse {
  task_id: string
  plan_id: string
  status: 'processing'
  ws_url: string
  message: string
}

export interface GenerateTripPlanOptions {
  signal?: AbortSignal
  onTaskCreated?: (task: SubmitTripPlanResponse) => void
  onTaskEvent?: (event: TripTaskEvent) => void
}

interface RuntimeSettingsApiResponse {
  success: boolean
  message?: string
  data?: Partial<BackendRuntimeSettings>
}

interface TripHistoryResponse {
  items?: TripHistoryItem[]
}

export const getRuntimeApiBaseUrl = (): string => {
  const saved = normalizeBaseUrl(readLocal(RUNTIME_API_BASE_STORAGE_KEY))
  return saved || DEFAULT_API_BASE_URL
}

export const setRuntimeApiBaseUrl = (value: string): string => {
  const normalized = normalizeBaseUrl(value) || DEFAULT_API_BASE_URL
  writeLocal(RUNTIME_API_BASE_STORAGE_KEY, normalized)
  return normalized
}

export const getRuntimeMapJsKey = (): string => {
  const saved = normalizeText(readLocal(RUNTIME_AMAP_WEB_JS_KEY_STORAGE_KEY))
  return saved || DEFAULT_AMAP_WEB_JS_KEY
}

export const setRuntimeMapJsKey = (value: string): string => {
  const normalized = normalizeText(value)
  writeLocal(RUNTIME_AMAP_WEB_JS_KEY_STORAGE_KEY, normalized)
  return normalized
}

export const getRuntimeGoogleMapsApiKey = (): string => {
  return normalizeText(readLocal(RUNTIME_GOOGLE_MAPS_API_KEY_STORAGE_KEY))
}

export const setRuntimeGoogleMapsApiKey = (value: string): string => {
  const normalized = normalizeText(value)
  writeLocal(RUNTIME_GOOGLE_MAPS_API_KEY_STORAGE_KEY, normalized)
  return normalized
}

const getWsBaseUrl = (): string => getRuntimeApiBaseUrl().replace(/^http/i, 'ws').replace(/\/+$/, '')

// ========== 用户记忆：本地生成并持久化匿名 user_id ==========
const USER_ID_STORAGE_KEY = 'tripstar.user_id'

export const getOrCreateUserId = (): string => {
  let uid = readLocal(USER_ID_STORAGE_KEY)
  if (!uid) {
    uid = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`
    writeLocal(USER_ID_STORAGE_KEY, uid)
  }
  return uid
}

const normalizeBackendRuntimeSettings = (
  data?: Partial<BackendRuntimeSettings>
): BackendRuntimeSettings => ({
  vite_amap_web_key: normalizeText(data?.vite_amap_web_key ?? DEFAULT_RUNTIME_BACKEND_SETTINGS.vite_amap_web_key),
  vite_amap_web_js_key: normalizeText(
    data?.vite_amap_web_js_key ?? DEFAULT_RUNTIME_BACKEND_SETTINGS.vite_amap_web_js_key
  ),
  google_maps_api_key: normalizeText(
    data?.google_maps_api_key ?? DEFAULT_RUNTIME_BACKEND_SETTINGS.google_maps_api_key
  ),
  google_maps_proxy: normalizeText(
    data?.google_maps_proxy ?? DEFAULT_RUNTIME_BACKEND_SETTINGS.google_maps_proxy
  ),
  xhs_cookie: normalizeText(data?.xhs_cookie ?? DEFAULT_RUNTIME_BACKEND_SETTINGS.xhs_cookie),
  openai_api_key: normalizeText(data?.openai_api_key ?? DEFAULT_RUNTIME_BACKEND_SETTINGS.openai_api_key),
  openai_base_url:
    normalizeText(data?.openai_base_url ?? DEFAULT_RUNTIME_BACKEND_SETTINGS.openai_base_url) ||
    DEFAULT_RUNTIME_BACKEND_SETTINGS.openai_base_url,
  openai_model:
    normalizeText(data?.openai_model ?? DEFAULT_RUNTIME_BACKEND_SETTINGS.openai_model) ||
    DEFAULT_RUNTIME_BACKEND_SETTINGS.openai_model,
})

const emitRuntimeSettingsUpdated = () => {
  notifySettingsChange(RUNTIME_SETTINGS_UPDATED_EVENT)
}

const apiClient = axios.create({
  timeout: 0, // 无超时限制，等待后端返回结果
  headers: {
    'Content-Type': 'application/json'
  }
})

// 请求拦截器
apiClient.interceptors.request.use(
  (config) => {
    config.baseURL ??= getRuntimeApiBaseUrl()
    if (import.meta.env.DEV) {
      console.log('发送请求:', config.method?.toUpperCase(), config.url)
    }
    return config
  },
  (error) => {
    console.error('请求错误:', error)
    return Promise.reject(error)
  }
)

// 响应拦截器
apiClient.interceptors.response.use(
  (response) => {
    if (import.meta.env.DEV) {
      console.log('收到响应:', response.status, response.config.url)
    }
    return response
  },
  (error) => {
    if (error.config?.url !== '/api/poi/photo') console.error('响应错误:', error.response?.status, error.message)
    return Promise.reject(error)
  }
)

const attractionPhotos = new Map<string, Promise<string>>()

export async function searchPois(keywords: string, city = '', citylimit = false, limit = 8): Promise<POIInfo[]> {
  const { data } = await apiClient.get<{ data: POIInfo[] }>('/api/poi/search', {
    params: { keywords, city, citylimit, limit }, timeout: 30000,
  })
  return data.data ?? []
}

export function fetchAttractionPhoto(name: string, city?: string): Promise<string> {
  const key = name.trim()
  if (!key) return Promise.resolve('')
  const cached = attractionPhotos.get(key)
  if (cached) return cached
  const request = apiClient.get('/api/poi/photo', { params: { name: key, city }, timeout: 12000 })
    .then(({ data }) => {
      const url = data?.data?.photo_url
      return typeof url === 'string' && /^https?:\/\//i.test(url) ? url : ''
    })
    .catch(() => '')
  attractionPhotos.set(key, request)
  return request
}

export async function testXhsCookie(baseURL?: string) {
  return (await apiClient.post<XhsCookieStatus>('/api/settings/test-xhs', null, { baseURL, timeout: 25000 })).data
}

export async function startXhsLogin(baseURL?: string, switchAccount = false): Promise<XhsLoginStatus> {
  return (await apiClient.post<XhsLoginStatus>('/api/settings/xhs/login/start', null, {
    baseURL, timeout: 15000, params: switchAccount ? { switch_account: true } : undefined,
  })).data
}

export async function getXhsLoginStatus(baseURL?: string): Promise<XhsLoginStatus> {
  const { data } = await apiClient.get<XhsLoginStatus>('/api/settings/xhs/login/status', { baseURL, timeout: 15000 })
  if (data.status === 'completed') attractionPhotos.clear()
  return data
}

export async function retryXhsLogin(sessionId: string, baseURL?: string): Promise<XhsLoginStatus> {
  return (await apiClient.post<XhsLoginStatus>('/api/settings/xhs/login/retry', null, {
    baseURL, timeout: 15000, params: { session_id: sessionId },
  })).data
}

export async function cancelXhsLogin(baseURL?: string): Promise<XhsLoginStatus> {
  return (await apiClient.post<XhsLoginStatus>('/api/settings/xhs/login/cancel', null, { baseURL, timeout: 25000 })).data
}

export async function importXhsCookie(raw: string, baseURL?: string): Promise<XhsCookieImportResponse> {
  const { data } = await apiClient.post<XhsCookieImportResponse>(
    '/api/settings/xhs/import-cookie', { raw }, { baseURL, timeout: 25000 }
  )
  if (data.success) attractionPhotos.clear()
  return data
}

export async function getBackendRuntimeSettings(baseURL?: string): Promise<BackendRuntimeSettings> {
  try {
    const response = await apiClient.get<RuntimeSettingsApiResponse>('/api/settings', { baseURL, timeout: 15000 })
    return normalizeBackendRuntimeSettings(response.data?.data)
  } catch (error: any) {
    throw new Error(error.response?.data?.detail || error.message || '读取配置失败')
  }
}

export async function updateBackendRuntimeSettings(
  updates: Partial<BackendRuntimeSettings>,
  baseURL?: string
): Promise<BackendRuntimeSettings> {
  try {
    const response = await apiClient.put<RuntimeSettingsApiResponse>('/api/settings', updates, { baseURL, timeout: 15000 })
    return normalizeBackendRuntimeSettings(response.data?.data)
  } catch (error: any) {
    throw new Error(error.response?.data?.detail || error.message || '保存配置失败')
  }
}

export async function getRuntimeSettings(baseURL?: string): Promise<RuntimeSettings> {
  const apiBaseUrl = normalizeBaseUrl(baseURL) || getRuntimeApiBaseUrl()
  const backend = await getBackendRuntimeSettings(apiBaseUrl)
  const current = apiBaseUrl === getRuntimeApiBaseUrl()
  const mapJsKey = (current && getRuntimeMapJsKey()) || backend.vite_amap_web_js_key

  // 同步 Google Maps API Key 到 localStorage 供前端地图组件读取
  if (current && backend.google_maps_api_key) {
    setRuntimeGoogleMapsApiKey(backend.google_maps_api_key)
  }

  return {
    api_base_url: apiBaseUrl,
    ...backend,
    vite_amap_web_js_key: mapJsKey,
  }
}

export async function saveRuntimeSettings(settings: RuntimeSettings): Promise<RuntimeSettings> {
  const previousApiBaseUrl = getRuntimeApiBaseUrl()
  const targetApiBaseUrl = normalizeBaseUrl(settings.api_base_url) || previousApiBaseUrl
  const updates: Partial<BackendRuntimeSettings> = {
    vite_amap_web_key: settings.vite_amap_web_key,
    vite_amap_web_js_key: settings.vite_amap_web_js_key,
    google_maps_api_key: settings.google_maps_api_key,
    google_maps_proxy: settings.google_maps_proxy,
    xhs_cookie: settings.xhs_cookie,
    openai_api_key: settings.openai_api_key,
    openai_base_url: settings.openai_base_url,
    openai_model: settings.openai_model,
  }
  const backend = await updateBackendRuntimeSettings(updates, targetApiBaseUrl)
  attractionPhotos.clear()
  const apiBaseUrl = setRuntimeApiBaseUrl(targetApiBaseUrl)
  const mapJsKey = setRuntimeMapJsKey(settings.vite_amap_web_js_key || backend.vite_amap_web_js_key)
  setRuntimeGoogleMapsApiKey(settings.google_maps_api_key || backend.google_maps_api_key)

  emitRuntimeSettingsUpdated()

  return {
    api_base_url: apiBaseUrl,
    ...backend,
    vite_amap_web_js_key: mapJsKey || backend.vite_amap_web_js_key,
  }
}

/**
 * 提交旅行规划任务（立即返回 task_id）
 */
export async function submitTripPlan(formData: TripFormData): Promise<SubmitTripPlanResponse> {
  try {
    const payload = { ...formData, user_id: getOrCreateUserId() }
    const response = await apiClient.post('/api/trip/plan', payload)
    return response.data
  } catch (error: any) {
    throw new Error(error.response?.data?.detail || error.message || t('api.submitTripPlanFailed'))
  }
}

/**
 * 轮询任务状态
 */
export async function pollTaskStatus(taskId: string): Promise<any> {
  try {
    const response = await apiClient.get(`/api/trip/status/${encodeURIComponent(taskId)}`, { timeout: 15000 })
    return response.data
  } catch (error: any) {
    console.error('查询任务状态失败:', error)
    throw new Error(error.response?.data?.detail || error.message || t('api.queryTaskStatusFailed'))
  }
}

export async function getTripHistory(limit = 8): Promise<TripHistoryItem[]> {
  try {
    const response = await apiClient.get<TripHistoryResponse>('/api/trip/history', {
      params: { limit },
    })
    return Array.isArray(response.data?.items) ? response.data.items : []
  } catch (error: any) {
    console.error('查询历史计划失败:', error)
    throw new Error(error.response?.data?.detail || error.message || t('api.queryTaskStatusFailed'))
  }
}

const resolveTaskWsUrl = (wsUrl: string): string =>
  wsUrl.startsWith('ws://') || wsUrl.startsWith('wss://') ? wsUrl : `${getWsBaseUrl()}${wsUrl}`

// Only transport errors should switch channels. A failed task is terminal.
class StreamDisconnected extends Error {}

function waiting(event: TripTaskEvent): TripPlanResponse {
  return { success: true, plan_id: event.plan_id, message: event.message, choice: event.choice }
}

function streamTask(
  connect: () => EventSource | WebSocket,
  options?: GenerateTripPlanOptions
): Promise<TripPlanResponse> {
  return new Promise((resolve, reject) => {
    const signal = options?.signal
    if (signal?.aborted) return reject(signal.reason)
    let stream: EventSource | WebSocket
    try { stream = connect() } catch { return reject(new StreamDisconnected()) }

    let closed = false
    const disconnect = () => finish(new StreamDisconnected())
    const abort = () => finish(signal?.reason ?? new Error('已停止跟踪'))
    // Proxies may accept a connection but buffer the initial task snapshot.
    const timer = setTimeout(disconnect, 15000)
    function finish(error?: unknown, result?: TripPlanResponse) {
      if (closed) return
      closed = true
      clearTimeout(timer)
      signal?.removeEventListener('abort', abort)
      stream.close()
      if (result) resolve(result)
      else reject(error)
    }

    signal?.addEventListener('abort', abort, { once: true })
    stream.onerror = disconnect
    if ('onclose' in stream) stream.onclose = disconnect
    stream.onmessage = (message: MessageEvent) => {
      if (closed) return
      let event: TripTaskEvent
      try { event = JSON.parse(message.data) } catch { return disconnect() }
      if (!event?.status) return disconnect()
      clearTimeout(timer)
      try { options?.onTaskEvent?.(event) } catch (error) { return finish(error) }
      if (event.status === 'completed' && event.result) finish(undefined, event.result)
      else if (event.status === 'waiting' && event.choice) finish(undefined, waiting(event))
      else if (event.status === 'failed') finish(new Error(event.error || event.message || t('api.generateTripPlanFailed')))
      else if (event.status !== 'processing') disconnect()
    }
  })
}

export function subscribeTripTaskSSE(taskId: string, options?: GenerateTripPlanOptions) {
  return streamTask(() => new EventSource(
    `${getRuntimeApiBaseUrl()}/api/trip/stream/${encodeURIComponent(taskId)}`
  ), options)
}

async function trackTask(taskId: string, options?: GenerateTripPlanOptions, wsUrl?: string) {
  const path = wsUrl || `/api/trip/ws/${encodeURIComponent(taskId)}`
  for (const subscribe of [
    () => subscribeTripTaskSSE(taskId, options),
    () => streamTask(() => new WebSocket(resolveTaskWsUrl(path)), options),
  ]) {
    try { return await subscribe() }
    catch (error) { if (!(error instanceof StreamDisconnected)) throw error }
  }

  // Reuse the same task ID. Never resubmit a paid request on transport errors.
  for (;;) {
    options?.signal?.throwIfAborted()
    const status = await pollTaskStatus(taskId)
    options?.signal?.throwIfAborted()
    const done = status.status !== 'processing'
    options?.onTaskEvent?.({
      ...status,
      stage: status.stage || (done ? status.status : 'submitted'),
      progress: status.progress ?? (done ? 100 : 0),
      message: status.message || status.progress_text || status.error || (done ? '规划完成' : '正在处理'),
    })
    if (status.status === 'completed' && status.result) return status.result as TripPlanResponse
    if (status.status === 'waiting' && status.choice) return waiting(status)
    if (done) throw new Error(status.error || t('api.generateTripPlanFailed'))
    await new Promise(resolve => setTimeout(resolve, 2500))
  }
}

export async function generateTripPlan(formData: TripFormData, options?: GenerateTripPlanOptions) {
  const task = await submitTripPlan(formData)
  options?.onTaskCreated?.(task)
  return trackTask(task.task_id, options, task.ws_url)
}

export function resumeTripPlan(taskId: string, options?: GenerateTripPlanOptions) {
  return trackTask(taskId, options)
}

export async function askTrip(payload: TripChatRequest, signal?: AbortSignal) {
  const ask = (path: string) => apiClient.post<TripChatResponse>(path, payload, { signal })
  try {
    return (await ask('/api/chat')).data
  } catch (error) {
    // Older deployments expose the same contract under /ask.
    if (!axios.isAxiosError(error) || ![404, 405].includes(error.response?.status ?? 0)) throw error
    return (await ask('/api/chat/ask')).data
  }
}

export async function askTripCopilot(payload: TripChatRequest, signal?: AbortSignal): Promise<CopilotResponse> {
  try {
    return (await apiClient.post<CopilotResponse>('/api/chat/copilot', payload, { signal })).data
  } catch (error) {
    if (!axios.isAxiosError(error) || ![404, 405].includes(error.response?.status ?? 0)) throw error
    return { ...await askTrip(payload, signal), rejected_actions: [] }
  }
}

const tripEditError = (error: unknown): Error => {
  const response = axios.isAxiosError(error) ? error.response : undefined
  const detail = response?.data?.detail
  return Object.assign(new Error(typeof detail === 'string' ? detail : '操作失败，请检查行程数据后重试。'),
    { status: response?.status })
}

export async function chooseTripRoute(taskId: string, route_id: RouteId): Promise<TripPlanResponse> {
  try {
    return (await apiClient.post<TripPlanResponse>(
      `/api/trip/tasks/${encodeURIComponent(taskId)}/choice`, { route_id }, { timeout: 105000 }
    )).data
  } catch (error) { throw tripEditError(error) }
}

export async function saveTripPlan(planId: string, plan: TripPlan, revision: number): Promise<TripPlanResponse> {
  try {
    const response = await apiClient.put(planPath(planId), { plan, expected_revision: revision })
    return response.data
  } catch (error) { throw tripEditError(error) }
}

export async function checkTripDay(planId: string, plan: TripPlan, dayIndex: number, revision: number): Promise<TripPlanResponse> {
  try {
    const response = await apiClient.post(`${planPath(planId)}/check-day`, {
      plan, day_index: dayIndex, expected_revision: revision,
    }, { timeout: 120000 })
    return response.data
  } catch (error) { throw tripEditError(error) }
}

export async function checkTripImpact(planId: string, plan: TripPlan, indices: number[], revision: number) {
  try {
    return (await apiClient.post<TripPlanResponse>(planPath(planId) + '/check-impact', {
      plan, day_indices: indices, expected_revision: revision,
    }, { timeout: 120000 })).data
  } catch (error) { throw tripEditError(error) }
}

export async function previewTripRepair(planId: string, plan: TripPlan, dayIndex: number, revision: number) {
  try {
    return (await apiClient.post<TripPlanResponse>(planPath(planId) + '/repair-preview', {
      plan, day_index: dayIndex, expected_revision: revision,
    }, { timeout: 75000 })).data
  } catch (error) { throw tripEditError(error) }
}

export async function replanTripDay(
  planId: string, plan: TripPlan, dayIndex: number, instruction: string, revision: number,
  onProgress?: (event: TripTaskEvent) => void,
): Promise<TripPlanResponse> {
  let task: SubmitTripPlanResponse
  try {
    const response = await apiClient.post(`${planPath(planId)}/replan-day`, {
      plan, day_index: dayIndex, instruction, expected_revision: revision,
    })
    task = response.data
  } catch (error) { throw tripEditError(error) }
  return trackTask(task.task_id, { onTaskEvent: onProgress }, task.ws_url)
}

/**
 * 健康检查
 */
export async function healthCheck(): Promise<any> {
  try {
    const response = await apiClient.get('/health')
    return response.data
  } catch (error: any) {
    console.error('健康检查失败:', error)
    throw new Error(error.message || t('api.healthCheckFailed'))
  }
}

// ========== 用户偏好记忆管理 ==========
export interface UserMemoryItem {
  memory_id: string
  content: string
  source: string
  weight: number
  create_time: number
  last_access_time: number
}

export async function listUserMemory(userId: string): Promise<UserMemoryItem[]> {
  const response = await apiClient.get('/api/memory/list', { params: { user_id: userId } })
  if (response.data?.code >= 400) throw new Error(response.data.msg)
  return response.data?.data ?? []
}

export async function addExplicitMemory(userId: string, content: string) {
  const response = await apiClient.post('/api/memory/add-explicit', null, {
    params: { user_id: userId, content },
  })
  return response.data
}

export async function clearUserMemory(userId: string) {
  const response = await apiClient.delete('/api/memory/clear', { params: { user_id: userId } })
  return response.data
}

export async function deleteMemoryItem(userId: string, memoryId: string) {
  const response = await apiClient.delete('/api/memory/item', {
    params: { user_id: userId, memory_id: memoryId },
  })
  return response.data
}

const planPath = (id: string) => `/api/trip/plans/${encodeURIComponent(id)}`
const cityPath = (city: string) => `/api/knowledge/cities/${encodeURIComponent(city)}`

export async function optimizeTripRoute(planId: string, plan: TripPlan, revision: number) {
  try {
    return (await apiClient.post<TripPlanResponse>(`${planPath(planId)}/optimize-route`, {
      plan, expected_revision: revision,
    })).data
  } catch (error) { throw tripEditError(error) }
}

export async function listPlanRevisions(planId: string) {
  return (await apiClient.get<{ items: PlanRevisionSummary[] }>(`${planPath(planId)}/revisions`)).data.items
}

export async function getPlanRevision(planId: string, revision: number, signal?: AbortSignal) {
  return (await apiClient.get<TripPlanResponse>(`${planPath(planId)}/revisions/${revision}`, { signal })).data
}

export async function searchXhsKnowledgeNotes(payload: { city: string; keywords?: string; limit?: number }) {
  return (await apiClient.post<XhsSearchResponse>('/api/knowledge/xhs/search', payload)).data
}

export async function ingestSelectedXhsNotes(payload: XhsIngestRequest) {
  return (await apiClient.post<GuideImportResponse>('/api/knowledge/xhs/ingest', payload)).data
}

export async function importKnowledgeGuide(payload: GuideImportRequest) {
  return (await apiClient.post<GuideImportResponse>('/api/knowledge/import', payload)).data
}

export async function listKnowledgeCities() {
  return (await apiClient.get<{ items: KnowledgeCitySummary[] }>('/api/knowledge/cities')).data.items
}

export async function retrieveKnowledge(city: string, query: string) {
  return (await apiClient.post<{
    mode: string; fallback: boolean; results: string[]; neighbors: string[]
  }>('/api/knowledge/retrieve', { city, query }, { timeout: 60000 })).data
}

export async function getKnowledgeCityDetail(city: string, filters?: KnowledgeFilters) {
  return (await apiClient.get<KnowledgeCityDetail>(cityPath(city), { params: filters })).data
}

export async function getKnowledgeCityGraph(city: string) {
  return (await apiClient.get<CityKnowledgeGraphData>(`${cityPath(city)}/graph`)).data
}

export async function deleteKnowledgePoi(poiKey: string) {
  return (await apiClient.delete<{ success: boolean; deleted: string }>(
    `/api/knowledge/pois/${encodeURIComponent(poiKey)}`
  )).data
}

export default apiClient

