import type { TripWarning } from '@/types'

// Keep these codes aligned with services.timeline. Unknown times may have severity "info".
const conflicts = new Set(['closed_day', 'outside_hours', 'insufficient_visit_time',
  'driving_limit', 'day_limit', 'previous_day_departure'])
export function warningKind(code = ''): keyof typeof warningLabels {
  if (conflicts.has(code)) return 'conflict'
  if (code.endsWith('_unknown') || code === 'location_outlier' || code === 'verification_incomplete') return 'unknown'
  return 'notice'
}

export const warningLabels = { conflict: '确认冲突', unknown: '待核实', notice: '建议与说明' }
export const warningColors = { conflict: '#e11d48', unknown: '#d97706', notice: '#64748b' }

export function groupWarnings(warnings: TripWarning[] = []) {
  const result: Record<ReturnType<typeof warningKind>, TripWarning[]> = { conflict: [], unknown: [], notice: [] }
  for (const warning of warnings) result[warningKind(warning.code)].push(warning)
  return result
}
