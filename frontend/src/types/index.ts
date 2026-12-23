// 类型定义

export interface CityStay {
  city: string
  days: number
}

export interface Location {
  longitude: number
  latitude: number
}

export interface POIInfo {
  id: string
  name: string
  type: string
  address: string
  location: Location
  tel?: string | null
  adcode?: string | null
  typecode?: string | null
  cityname?: string | null
  adname?: string | null
  pname?: string | null
}

export interface Attraction {
  visit_id?: string
  name: string
  address: string
  location: Location
  visit_duration: number
  description: string
  category?: string
  rating?: number
  image_url?: string
  ticket_price?: number
  name_zh?: string
  poi_id?: string
  locked?: boolean
  reservation_required?: boolean
  reservation_tips?: string
  sources?: SourceReference[]
  ticket_price_source?: 'estimated' | 'manual'
  opening_hours?: { provider: 'amap'; weekly_text: string; today_text: string; fetched_at: string; status: 'available' | 'unknown' }
  estimated_arrival?: string | null
  estimated_departure?: string | null
  travel_minutes?: number | null
  travel_source?: 'amap' | 'unknown'
}

export interface SourceReference {
  kind: 'xhs' | 'amap' | 'note'
  title: string
  url: string
  fetched_at: string
}

export interface TripWarning {
  code: string
  message: string
  severity: 'warning' | 'info'
  attraction_index?: number | null
}

export interface Meal {
  type: 'breakfast' | 'lunch' | 'dinner' | 'snack'
  name: string
  address?: string
  location?: Location
  description?: string
  poi_id?: string | null
  sources?: SourceReference[]
  estimated_cost?: number
}

export interface Hotel {
  name: string
  address: string
  location?: Location
  price_range: string
  rating: string
  distance: string
  type: string
  poi_id?: string | null
  sources?: SourceReference[]
  estimated_cost?: number
}

export interface Budget {
  total_attractions: number
  total_hotels: number
  total_meals: number
  total_transportation: number
  total_inter_city_transport?: number
  total: number
}

export interface RouteEndpoint {
  role: 'hotel' | 'hub' | 'place' | 'none'
  display_name: string
  poi_name: string
  poi_id: string
  location?: { longitude: number; latitude: number } | null
  status: 'verified' | 'pending' | 'conflict' | 'not_required'
  reason: string
  candidates: string[]
  travel_status: 'verified' | 'estimated' | 'pending' | 'not_required'
}

export interface DayPlan {
  date: string
  day_index: number
  city?: string
  day_type?: 'sightseeing' | 'transfer' | 'mixed' | 'arrival' | 'departure' | 'rest'
  zone?: string
  overnight_zone?: string
  start_anchor?: string | null
  end_anchor?: string | null
  start_source?: 'legacy' | 'form' | 'notes' | 'generated' | 'pending' | 'visits' | 'edited'
  end_source?: DayPlan['start_source']
  flexible_start?: boolean
  is_transfer_day?: boolean
  transfer_info?: string
  description: string
  transportation: string
  accommodation: string
  hotel?: Hotel | null
  accommodation_cost?: number
  attractions: Attraction[]
  meals: Meal[]
  start_time?: string
  wait_before?: Record<number, number>
  timing?: { meal_minutes: number; rest_minutes: number; max_driving_minutes?: number | null; max_day_minutes?: number | null }
  timeline?: {
    status: 'PASS' | 'WARN_UNVERIFIED' | 'FAIL_HARD'
    suggested_departure?: string | null
    estimated_finish?: string | null
    origin?: RouteEndpoint | null
    destination?: RouteEndpoint | null
    inbound_minutes?: number | null
    outbound_minutes?: number | null
    travel_minutes?: number | null
    break_minutes: number
    total_minutes?: number | null
  } | null
  warnings?: TripWarning[]
  schedule_checked_at?: string
  schedule_stale?: boolean
}

export interface WeatherInfo {
  date: string
  city?: string
  day_weather: string
  night_weather: string
  day_temp: number
  night_temp: number
  wind_direction: string
  wind_power: string
}

export interface DecisionRecord {
  basis?: unknown[][]
  id: string
  kind: 'repair' | 'structure'
  revision: number
  visit_ids: string[]
  day_indices: number[]
  codes: string[]
  evidence: string[]
  summary: string
  before: string[]
  after: string[]
  checked_at: string
  before_count: number
  after_count: number
}

export interface PlanningReport {
  comparison?: {
    compared_at: number
    rule_version: number
    options: { route_id: RouteId, missing: string[], conflicts: number, unknown: number,
      unsourced: number, peak_minutes: number | null, distance_km: number }[]
    recommended: RouteId | null
    selected: RouteId
  } | null
  elapsed_ms: number
  stage_ms: Record<string, number>
  llm_calls: number
  tokens: number
  graph_hits: number
  gap_queries: number
  gap_hits: number
  candidates: number
  verified_legs: number
  review_attempts: number
  review_accepted: number
  unverified: number
  conflicts: number
  selected_route: string
  comparison_ms: number
  comparison_tokens: number
}

export type RouteId = 'primary' | 'alternative'
export interface RouteDecision {
  recommended: RouteId | null
  options: {
    route_id: RouteId
    title: string
    days: { city: string, zone: string, overnight: string, stops: string[], day_type: string }[]
    missing: string[]
    conflicts: number
    unknown: number
    peak_minutes: number | null
    distance_km: number
    stops: number
    sourced: number
    budget: number | null
  }[]
}

export interface TripPlan {
  decisions?: DecisionRecord[]
  planning_report?: PlanningReport | null
  scope?: string
  route_mode?: string
  planning_brief?: (Record<string, unknown> & { tradeoffs?: string[] }) | null
  focus_notes?: string
  collection_notices?: string[]
  city: string
  cities?: string[]
  start_date: string
  end_date: string
  days: DayPlan[]
  weather_info: WeatherInfo[]
  overall_suggestions: string
  budget?: Budget
}

export interface TripFormData {
  access?: { mode: 'full' | 'visits'; origin?: string; destination?: string }
  flexible_start?: boolean
  first_arrival?: string
  compare_routes?: boolean
  timing?: DayPlan['timing']
  scope?: 'auto' | 'city' | 'province' | 'region'
  route_mode?: 'auto' | 'strict_stays' | 'regional_loop'
  city: string
  cities?: CityStay[]
  start_date: string
  end_date: string
  travel_days: number
  transportation: string
  accommodation: string
  preferences: string[]
  free_text_input: string
  language?: string
  user_id?: string
}

export interface TripPlanResponse {
  choice?: RouteDecision
  success: boolean
  message: string
  plan_id?: string
  data?: TripPlan
  graph_data?: KnowledgeGraphData
  revision?: number
}

export interface TripHistoryItem {
  plan_id: string
  task_id: string
  city: string
  start_date: string
  end_date: string
  travel_days: number
  updated_at: string
  overall_suggestions?: string
}

export type TripTaskStatus = 'processing' | 'waiting' | 'completed' | 'failed'

export type TripTaskStage =
  | 'submitted'
  | 'initializing'
  | 'intent_analysis'
  | 'attraction_search'
  | 'route_skeleton'
  | 'accommodation_search'
  | 'weather_search'
  | 'hotel_search'
  | 'planning'
  | 'plan_repair'
  | 'feasibility_check'
  | 'route_alternative'
  | 'route_compare'
  | 'route_choice'
  | 'graph_building'
  | 'completed'
  | 'failed'

export interface TripTaskEvent {
  choice?: RouteDecision
  task_id: string
  plan_id: string
  status: TripTaskStatus
  stage: TripTaskStage
  progress: number
  message: string
  error?: string
  result?: TripPlanResponse
}

export interface BackendRuntimeSettings {
  vite_amap_web_key: string
  vite_amap_web_js_key: string
  google_maps_api_key: string
  google_maps_proxy: string
  xhs_cookie: string
  openai_api_key: string
  openai_base_url: string
  openai_model: string
}

export interface RuntimeSettings {
  api_base_url: string
  vite_amap_web_key: string
  vite_amap_web_js_key: string
  google_maps_api_key: string
  google_maps_proxy: string
  xhs_cookie: string
  openai_api_key: string
  openai_base_url: string
  openai_model: string
}

// ============ 知识图谱类型 ============

export interface GraphNode {
  visit_id?: string
  warning_kind?: 'conflict' | 'unknown' | 'notice'
  code?: string
  node_type?: string
  day_index?: number
  attraction_index?: number | null
  has_warning?: boolean
  warnings?: string[]
  reservation_required?: boolean
  reservation_tips?: string
  location?: Location
  sources_count?: number
  url?: string
  kind?: string
  source_kind?: SourceReference['kind']
  id: string
  name: string
  category: number
  symbolSize: number
  itemStyle?: { color: string }
  value?: string
}

export interface GraphEdge {
  edge_type?: string
  travel_minutes?: number | null
  relation?: string
  weight?: number
  distance_km?: number | null
  url?: string
  kind?: SourceReference['kind']
  source: string
  target: string
  label?: string
}

export interface GraphCategory {
  name: string
  itemStyle?: { color: string }
}

export interface KnowledgeGraphData {
  nodes: GraphNode[]
  edges: GraphEdge[]
  categories: GraphCategory[]
}

// ============ AI 行程问答类型 ============

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
}

export interface TripChatRequest {
  message: string
  trip_plan: object
  history: ChatMessage[]
  plan_id?: string
}

export interface TripChatResponse {
  success: boolean
  reply: string
}

export interface CopilotDiffItem {
  day_index: number
  action: string
  description: string
  before?: string | null
  after?: string | null
}

export interface CopilotDiff {
  summary: string
  changes: CopilotDiffItem[]
  budget_before: number
  budget_after: number
  budget_delta: number
  distance_before_km: number
  distance_after_km: number
}

export interface CopilotResponse extends TripChatResponse {
  proposed_plan?: TripPlan | null
  proposed_graph?: KnowledgeGraphData | null
  diff?: CopilotDiff | null
  rejected_actions: string[]
}

export interface ChatEntry extends ChatMessage {
  diff?: CopilotDiff | null
  proposedPlan?: TripPlan | null
  proposedGraph?: KnowledgeGraphData | null
  rejectedActions?: string[]
  applied?: boolean
}

export interface PlanRevisionSummary {
  plan_id: string
  revision: number
  change_summary: string
  created_at: string
}

export interface KnowledgeCitySummary {
  city: string
  poi_count: number
  note_count: number
  edge_count: number
  last_updated: string
}

export interface KnowledgePoi {
  poi_key: string
  city: string
  name: string
  category: string
  zone: string
  address: string
  longitude: number | null
  latitude: number | null
  recommended_duration: number
  summary: string
  pitfalls: string
  reservation_required: boolean
  reservation_tips: string
  tags: string[]
  sources: SourceReference[]
  mention_count: number
  updated_at: string
}

export interface KnowledgeEdge {
  id: number
  city: string
  source_poi_key: string
  target_poi_key: string
  relation: string
  weight: number
  evidence_note_id: string
  metadata: Record<string, unknown>
  updated_at: string
}

export interface KnowledgeNote {
  note_id: string
  city: string
  source_kind: string
  title: string
  url: string
  raw_text: string
  keywords: string
  fetched_at: string
  expires_at: string | null
}

export interface KnowledgeCityDetail {
  city: string
  pois: KnowledgePoi[]
  edges: KnowledgeEdge[]
  notes: KnowledgeNote[]
}

export interface KnowledgeFilters {
  category?: string
  tag?: string
  limit?: number
}

export interface CityKnowledgeGraphData extends KnowledgeGraphData {
  city: string
  stats: {
    city: string
    node_count: number
    edge_count: number
    poi_count: number
    zone_count: number
    paired_edge_count: number
    nearby_edge_count: number
    top_hubs: { poi_key: string; name: string; score: number }[]
  }
}

export interface XhsNotePreview {
  note_id: string
  title: string
  text: string
  excerpt: string
  url: string
  author: string
  likes: string | number
  cover_url: string
  fetched_at: string
  already_imported: boolean
}

export interface XhsSearchResponse {
  success: boolean
  city: string
  keywords: string
  items: XhsNotePreview[]
}

export interface XhsIngestRequest {
  city: string
  keywords?: string
  notes: Pick<XhsNotePreview, 'note_id' | 'title' | 'url' | 'text' | 'fetched_at'>[]
}

export interface XhsCookieStatus {
  valid: boolean
  reason?: 'unconfigured' | 'expired' | 'error'
  message: string
}

export interface XhsLoginStatus {
  can_retry?: boolean
  session_id: string
  status: 'idle' | 'launching' | 'waiting_login' | 'verifying' | 'completed' | 'failed' | 'cancelled'
  message: string
  valid?: boolean
  settings?: Partial<BackendRuntimeSettings> | null
}

export interface XhsCookieImportResponse {
  success: boolean
  valid: boolean
  reason?: string
  message: string
  data?: Partial<BackendRuntimeSettings>
}

export interface GuideImportRequest {
  city: string
  content: string
  title?: string
  url?: string
}

export interface GuideImportResponse {
  success: boolean
  city: string
  notes_saved: number
  pois_saved: number
  edges_saved: number
  pois: KnowledgePoi[]
}
