import type { Attraction, Budget, Hotel, Location, SourceReference, TripPlan } from '@/types'

export const sourceNames = { xhs: '小红书', amap: '高德核验', note: '导入攻略' }
export const mealNames = { breakfast: '早餐', lunch: '午餐', dinner: '晚餐', snack: '小吃' }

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

export type Position = [number, number]

export function stopPosition(location?: Location): Position | null {
  if (!location) return null
  const { longitude: x, latitude: y } = location
  return Number.isFinite(x) && Number.isFinite(y) && Math.abs(x) <= 180 && Math.abs(y) <= 90 && (x || y)
    ? [x, y] : null
}

function hotelAnchor(hotel?: Hotel) {
  const position = stopPosition(hotel?.location)
  // Keep hotel bounds in sync with backend/app/services/geo.py.
  if (!hotel || !position || position[0] < 73 || position[0] > 136 || position[1] < 18 || position[1] > 54) return null
  return { kind: 'hotel' as const, label: hotel.name, address: hotel.address, position }
}

function stopAnchor(stop?: Attraction) {
  return stop ? { kind: 'stop' as const, label: stop.name, address: stop.address, position: stopPosition(stop.location) } : null
}

export function resolveDayEndpoints(plan: TripPlan, dayIndex: number) {
  const day = plan.days[dayIndex]
  if (!day) return { startAnchor: null, endAnchor: null }
  const previous = plan.days[dayIndex - 1]
  const sameCity = previous && (previous.city || plan.city) === (day.city || plan.city)
  const current = hotelAnchor(day.hotel)
  return {
    startAnchor: (sameCity ? hotelAnchor(previous.hotel) : null) ?? current ?? stopAnchor(day.attractions[0]),
    endAnchor: current ?? stopAnchor(day.attractions[day.attractions.length - 1]),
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
