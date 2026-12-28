const KEY = 'eosSocialVisit'
/** Opening the page again after less than this is still the same visit. */
const SAME_VISIT = 15 * 60

interface Visit { at: number; before: number | null }

function saved(): Visit | null {
  try {
    const visit = JSON.parse(localStorage.getItem(KEY) || '') as Partial<Visit>
    return typeof visit.at === 'number' ? { at: visit.at, before: typeof visit.before === 'number' ? visit.before : null } : null
  } catch { return null }
}

/** When the visit before this one ended; null on the first. */
export function lastVisit(now: number): number | null {
  const last = saved()
  return !last ? null : now - last.at > SAME_VISIT ? last.at : last.before
}

export function rememberVisit(now: number, before: number | null): void {
  localStorage.setItem(KEY, JSON.stringify({ at: now, before } satisfies Visit))
}
