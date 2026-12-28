import type { DigestItem, DigestReport } from '../../shared/types'

export interface ReportView { link: string; tier: 'primary' | 'secondary' | 'social'; relation?: string; publisher?: string; title?: string }

function reportTier(report: DigestReport): ReportView['tier'] {
  return report.source_tier === 'primary' || report.source_tier === 'social' ? report.source_tier : 'secondary'
}

/** One report for each source: the representative one, otherwise the newest. */
export function representativeReports(item: DigestItem): ReportView[] {
  if (!item.reports?.length) {
    const sourceCount = Math.max(1, item.source_ids?.length || 0)
    return (item.links || []).slice(0, sourceCount).map((link, index) => ({ link, tier: item.source_tiers?.[index] || 'secondary' }))
  }
  const bySource = new Map<string, DigestReport>()
  for (const report of item.reports) {
    if (!report.url) continue
    const key = report.source_id || report.url
    const previous = bySource.get(key)
    if (!previous || Number(Boolean(report.is_representative)) > Number(Boolean(previous.is_representative)) ||
      (Boolean(report.is_representative) === Boolean(previous.is_representative) &&
       Number(report.published_at || 0) > Number(previous.published_at || 0))) bySource.set(key, report)
  }
  return [...bySource.values()].map((report) => ({
    link: report.url as string, tier: reportTier(report), relation: report.relation, publisher: report.publisher, title: report.title,
  }))
}

export type SummaryPart = { text: string } | { cites: number }

/** Splits "……[2][4]" so that every number can be tapped; numbers without an item stay text. */
export function citedSummary(summary: string, items: number): SummaryPart[] {
  const parts: SummaryPart[] = []
  let rest = 0
  for (const match of summary.matchAll(/\[(\d{1,3}(?:\s*[,，、]\s*\d{1,3})*)\]/g)) {
    const numbers = (match[1] || '').split(/[,，、]/).map(Number)
    if (!numbers.every((number) => number >= 1 && number <= items)) continue
    if (match.index > rest) parts.push({ text: summary.slice(rest, match.index) })
    parts.push(...numbers.map((cites) => ({ cites })))
    rest = match.index + match[0].length
  }
  if (rest < summary.length) parts.push({ text: summary.slice(rest) })
  return parts
}
