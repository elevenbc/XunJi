import type { GraphNode, KnowledgeGraphData, TripPlan } from '@/types'
import { mealNames } from '@/utils/tripDetails'

const categories = {
  day: '日程', attraction: '景点', hotel: '酒店', meal: '餐饮', budget: '预算', source: '来源证据', risk: '风险提醒',
}

// Only rebuild relationships owned by the edited day. Keep stable attraction IDs
// and shared source nodes so that other days' evidence remains connected.
export function updateDayGraph(graph: KnowledgeGraphData, plan: TripPlan, d: number, order: number[]) {
  const day = plan.days[d]
  const old = graph.nodes.filter(n => n.day_index === d)
  const previous = old.filter(n => n.node_type === 'attraction')
  const removed = new Set(old.filter(n => ['meal', 'hotel', 'risk'].includes(n.node_type ?? '') ||
    (n.node_type === 'attraction' && !order.includes(n.attraction_index!))).map(n => n.id))
  const sources = new Set<string>()
  graph.edges = graph.edges.filter(e => {
    const owned = previous.some(n => n.id === e.source)
    if (owned && e.edge_type === 'evidence') sources.add(e.target)
    return !(removed.has(e.source) || removed.has(e.target) ||
      (owned && (e.edge_type === 'route' || e.edge_type === 'evidence')))
  })
  graph.nodes = graph.nodes.filter(n => !removed.has(n.id))

  function add(type: keyof typeof categories, id: string, name: string, value = '') {
    let category = graph.categories.findIndex(c => c.name === categories[type])
    if (category < 0) category = graph.categories.push({ name: categories[type] }) - 1
    const node: GraphNode = { id, name, value, node_type: type, category, symbolSize: type === 'attraction' ? 35 : 26 }
    if (type !== 'budget' && type !== 'source') node.day_index = d
    graph.nodes.push(node)
    return node
  }

  const stops = day.attractions.map((stop, i) => {
    let node = previous.find(n => n.attraction_index === order[i])
    if (!node) {
      let id = 'manual_' + d + '_' + i
      while (graph.nodes.some(n => n.id === id)) id += '_'
      node = add('attraction', id, stop.name)
    }
    return node
  })
  stops.forEach((node, i) => {
    const a = day.attractions[i]
    node.name = a.name
    node.attraction_index = i
    node.location = { ...a.location }
    node.value = [a.address, a.visit_duration + ' 分钟', '门票 ¥' + (a.ticket_price ?? 0), a.description].filter(Boolean).join(' · ')
    node.reservation_required = a.reservation_required
    node.reservation_tips = a.reservation_tips
    node.sources_count = a.sources?.length ?? 0
    node.warnings = day.warnings?.filter(w => w.attraction_index === i).map(w => w.message) ?? []
    node.has_warning = !!node.warnings.length
    if (node.itemStyle && !node.has_warning) node.itemStyle = { color: node.itemStyle.color }
    if (i) graph.edges.push({ source: stops[i - 1].id, target: node.id, edge_type: 'route',
      travel_minutes: a.travel_minutes, label: '下一站' })
  })

  const parent = old.find(n => n.node_type === 'day') ?? add('day', 'day_' + d, '第' + (d + 1) + '天', day.date)
  function link(target: GraphNode, label: string) {
    if (!graph.edges.some(e => e.source === parent.id && e.target === target.id))
      graph.edges.push({ source: parent.id, target: target.id, label })
  }
  stops.forEach((node, i) => {
    link(node, '游览')
    for (const s of day.attractions[i].sources ?? []) {
      const source = graph.nodes.find(n => n.node_type === 'source' && n.source_kind === s.kind &&
        (s.url ? n.url === s.url : n.name === s.title)) ??
        add('source', 'source_' + s.kind + '_' + (s.url || s.title), s.title, s.url)
      source.url = s.url
      source.source_kind = s.kind
      graph.edges.push({ source: node.id, target: source.id, edge_type: 'evidence', kind: s.kind, url: s.url, label: '来源' })
    }
  })
  for (const edge of graph.edges) sources.delete(edge.target)
  graph.nodes = graph.nodes.filter(n => !sources.has(n.id))
  day.warnings?.forEach((warning, i) => {
    const risk = add('risk', 'risk_' + d + '_' + i, warning.message.slice(0, 30), warning.message)
    risk.attraction_index = warning.attraction_index
    const target = stops[warning.attraction_index ?? -1] ?? parent
    graph.edges.push({ source: target.id, target: risk.id, edge_type: 'warning', label: '提醒' })
  })
  if (day.hotel) {
    const hotel = add('hotel', 'hotel_' + d, day.hotel.name, '¥' + (day.hotel.estimated_cost ?? 0) + '/晚')
    hotel.location = day.hotel.location
    link(hotel, '入住')
  }
  day.meals.forEach((m, i) => {
    const label = mealNames[m.type] || m.type
    link(add('meal', 'meal_' + d + '_' + i, label + ' · ' + m.name, '¥' + (m.estimated_cost ?? 0)), label)
  })
  const b = plan.budget
  if (!b) return
  const total = graph.nodes.find(n => n.id === 'budget_total') ?? add('budget', 'budget_total', '')
  total.name = '总预算 ¥' + b.total
  for (const [key, label, amount] of [
    ['attraction', '景点门票', b.total_attractions], ['hotel', '酒店住宿', b.total_hotels], ['meal', '餐饮', b.total_meals],
  ] as const) {
    const id = 'budget_budget_' + key
    let node = graph.nodes.find(n => n.id === id)
    if (!node && amount) {
      node = add('budget', id, '')
      graph.edges.push({ source: total.id, target: id, label })
    }
    if (node) node.name = label + ' ¥' + amount
  }
}
