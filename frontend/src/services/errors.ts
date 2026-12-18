export function errorMessage(error: unknown, fallback = '操作失败，请稍后重试') {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (error instanceof Error && error.message && !/network error|request failed|fetch failed/i.test(error.message)) {
    return error.message
  }
  return fallback
}
