export const timeGapMs = 5 * 60 * 1000

export function questionTime(value?: string | null): string | undefined {
  if (!value || !Number.isFinite(Date.parse(value))) return
  return new Date(value).toLocaleString('zh-CN', { hour12: false })
}

export function showQuestionTime(current?: string | null, previous?: string | null): boolean {
  if (!current || !Number.isFinite(Date.parse(current))) return false
  if (!previous || !Number.isFinite(Date.parse(previous))) return true
  const now = new Date(current)
  const before = new Date(previous)
  return now.toDateString() !== before.toDateString() || now.getTime() - before.getTime() >= timeGapMs
}
