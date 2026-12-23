import type { Attraction, Budget, DayPlan, Hotel, Location, RouteEndpoint, SourceReference, TripPlan } from '@/types'

export const sourceNames = { xhs: '小红书', amap: '高德核验', note: '导入攻略' }
export const mealNames = { breakfast: '早餐', lunch: '午餐', dinner: '晚餐', snack: '小吃' }

export function allowsEmptyDay(day: DayPlan) {
  return !!day.is_transfer_day || ['transfer', 'arrival', 'departure', 'rest'].includes(day.day_type ?? '')
}

// Legacy plans have no structured intent, so infer focus terms from the original notes.
const focusFiller = /其中|一定要|必须|重点|主要|希望|想要|优先|安排|多玩|深度|游览|游玩|偏向|最好|可以|一些|尽量|我们|这次|喜欢|参观|打卡|体验|品尝|以及|还有|然后|[一二两三四五六七八九十半\d]+天|带父母|带孩子|带老人|出行|每天|点后出发|[是的在去玩想要也请看吃逛]/g
const priority = (text: string) => Number(/重点|优先|必须|一定要/.test(text))

export function extractFocusTerms(focusNotes?: string): string[] {
  const terms = new Map<string, string>()
  const clauses = focusNotes?.match(/[\u4e00-\u9fffA-Za-z0-9]+/g) ?? []
  clauses.sort((a, b) => priority(b) - priority(a))
  for (const clause of clauses) {
    if (/不要|不想|别去|不去|不吃|避开|避免|少走|不安排/.test(clause)) continue
    for (const term of clause.replace(focusFiller, ' ').split(/(?<=\S\S)[和与](?=\S\S)|\s+/)) {
      if (term.length < 2 || term.length > 16 || /^\d+$/.test(term)) continue
      if (!terms.has(term.toLowerCase())) terms.set(term.toLowerCase(), term)
      if (terms.size === 4) return [...terms.values()]
    }
  }
  return [...terms.values()]
}

export function matchesFocusTerms(text: string, terms: string[]): boolean {
  const value = text.toLowerCase()
  return terms.some(term => !!term && value.includes(term.toLowerCase()))
}

export function sourceLink(url: string, kind: SourceReference['kind'] = 'note') {
  try {
    const parsed = new URL(url)
    if (!['https:', 'http:'].includes(parsed.protocol) || parsed.username || parsed.password) return
    const host = (domain: string) => parsed.hostname === domain || parsed.hostname.endsWith('.' + domain)
    if (kind === 'amap' && !host('amap.com')) return
    if (kind === 'xhs' && !host('xiaohongshu.com') && !host('xhslink.com')) return
    return parsed.href
  } catch { /* A note can be local. */ }
}

export const cityRoute = (plan: TripPlan) => plan.cities?.join(' → ') || plan.city

export function cityKey(name?: string) {
  return name?.trim().replace(/^中国-/, '').replace(/(?:地区|自治州|市|县|区)$/, '') ?? ''
}

export type Position = [number, number]

export function stopPosition(location?: Location): Position | null {
  if (!location) return null
  const { longitude: x, latitude: y } = location
  return Number.isFinite(x) && Number.isFinite(y) && Math.abs(x) <= 180 && Math.abs(y) <= 90 && (x || y)
    ? [x, y] : null
}

export function domesticPosition(x: number, y: number) {
  return Number.isFinite(x) && Number.isFinite(y) && x >= 72 && x <= 136 && y >= 3 && y <= 54
}

function hotelAnchor(hotel?: Hotel | null) {
  const position = stopPosition(hotel?.location)
  // Keep hotel bounds in sync with backend/app/services/geo.py.
  if (!hotel || !position || !domesticPosition(...position)) return null
  return { kind: 'hotel' as const, label: hotel.name, address: hotel.address, position }
}

function stopAnchor(stop?: Attraction) {
  return stop ? { kind: 'stop' as const, label: stop.name, address: stop.address, position: stopPosition(stop.location) } : null
}

function namedAnchor(label: string | null | undefined, fallback: ReturnType<typeof hotelAnchor | typeof stopAnchor>) {
  if (!label?.trim() || fallback?.label === label) return fallback
  // A named airport or station has no verified coordinates in a legacy plan.
  return { kind: 'label' as const, label, address: '', position: null }
}

function resolvedAnchor(ep?: RouteEndpoint | null) {
  if (!ep || ep.status === 'not_required') return null
  const position = ep.status === 'verified' && ep.location ? stopPosition(ep.location) : null
  return { kind: 'label' as const, label: ep.poi_name || ep.display_name || '待确认', address: '',
    position: position && domesticPosition(...position) ? position : null }
}

export function resolveDayEndpoints(plan: TripPlan, dayIndex: number) {
  const day = plan.days[dayIndex]
  if (!day) return { startAnchor: null, endAnchor: null, startHotel: null, endHotel: null }
  const previous = plan.days[dayIndex - 1]
  const sameCity = previous && cityKey(previous.city || plan.city) === cityKey(day.city || plan.city)
  const loop = plan.route_mode === 'regional_loop' || plan.scope === 'province' || plan.scope === 'region'
  const current = hotelAnchor(day.hotel)
  const origin = previous && (sameCity || loop || day.is_transfer_day || day.day_type === 'transfer')
    ? hotelAnchor(previous.hotel) : null
  const timeline = !day.schedule_stale ? day.timeline : null
  if (timeline?.origin && timeline.destination) {
    const startHotel = timeline.origin.reason === 'selected_hotel' ? hotelAnchor(previous?.hotel) : null
    const endHotel = timeline.destination.reason === 'selected_hotel' ? current : null
    return {
      startHotel, endHotel,
      startAnchor: startHotel ?? resolvedAnchor(timeline.origin),
      endAnchor: endHotel ?? resolvedAnchor(timeline.destination),
    }
  }
  return {
    startHotel: !day.start_anchor || day.start_anchor === previous?.overnight_zone ? origin : null,
    endHotel: day.overnight_zone && (!day.end_anchor || day.end_anchor === day.overnight_zone) ? current : null,
    startAnchor: namedAnchor(day.start_anchor || previous?.overnight_zone || (!origin && day.zone) || null,
      origin ?? (day.attractions.length ? current ?? stopAnchor(day.attractions[0]) : null)),
    endAnchor: namedAnchor(day.end_anchor || day.overnight_zone, current ?? stopAnchor(day.attractions[day.attractions.length - 1])),
  }
}

const suggestionLabels = {
  booking: '预约与门票', transport: '交通与路线', dining_stay: '餐饮与住宿', weather_gear: '天气与穿搭', tips: '实用避坑',
}

function suggestionCategory(text: string): keyof typeof suggestionLabels {
  if (/预约|抢票|门票|闭馆|周一|身份证|放票/.test(text)) return 'booking'
  if (/地铁|公交|打车|自驾|高铁|机场|交通|步行|错峰|出发|折返/.test(text)) return 'transport'
  if (/美食|餐厅|小吃|酒店|住宿|入住|商圈/.test(text)) return 'dining_stay'
  if (/天气|防晒|雨伞|雨|温差|外套|穿|鞋|保暖|高原/.test(text)) return 'weather_gear'
  return 'tips'
}

export function parseTravelSuggestions(raw: string) {
  const items = new Set<string>()
  // Avoid splitting decimal prices, distances and dates like 6.18.
  const markers = /[\r\n]+|[①-⑳]|•[ \t]*|(?:^|(?<=[\s。；：]))(?:\d+(?:\.(?!\d)|、)|-[ \t]+)/u
  for (const part of raw.trim().split(markers)) {
    const item = part.trim().replace(/\s+/g, ' ')
    for (const line of item.length > 90 ? item.split(/(?<=[。；])/) : [item]) {
      if (line.trim()) items.add(line.trim())
    }
  }
  return Array.from(items, text => {
    const category = suggestionCategory(text)
    return { category, label: suggestionLabels[category], text }
  })
}

export function visitTime(stop: Attraction) {
  return [stop.estimated_arrival, stop.estimated_departure].filter(Boolean).join(' - ')
}

export function budgetItems(b: Budget) {
  return [
    { name: '景点门票', value: b.total_attractions, color: '#0d9488' },
    { name: '酒店住宿', value: b.total_hotels, color: '#3b82f6' },
    { name: '餐饮', value: b.total_meals, color: '#f59e0b' },
    { name: '市内交通', value: b.total_transportation, color: '#8b5cf6' },
    { name: '城际交通', value: b.total_inter_city_transport ?? 0, color: '#f43f5e' },
  ]
}
