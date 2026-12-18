import type { Attraction, Budget, SourceReference, TripPlan } from '@/types'

export const sourceNames = { xhs: '小红书', amap: '高德', note: '笔记' }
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
