import type { ManagedRule, ManagedSource, NewsCatalogEntry, SourceContribution, SourceState, Tone } from '../../shared/types'
import { relativeTime } from '../../shared/time'

export interface SourceRow {
  id: string
  name: string
  section: string
  enabled: boolean
  /** Null for the sources that are part of the installation and not edited here. */
  source: ManagedSource | null
  state: SourceState | undefined
  gave: SourceContribution | undefined
}

/** Everything known about each source on one line: the configuration, its last check and what it contributed. */
export function sourceRows(sources: ManagedSource[], states: SourceState[], report: SourceContribution[]): SourceRow[] {
  const ids = new Set([...sources.map((item) => item.id), ...states.map((item) => item.source_id), ...report.map((item) => item.source_id)])
  const rows = [...ids].map((id): SourceRow => {
    const source = sources.find((item) => item.id === id) || null
    const state = states.find((item) => item.source_id === id)
    const gave = report.find((item) => item.source_id === id)
    return { id, source, state, gave, // The report already names a source together with its section.
      name: gave?.name || source?.publisher || id, section: gave ? '' : source?.section || '',
      enabled: source ? source.enabled !== false : state ? state.runtime_status !== 'disabled' : gave?.enabled !== false }
  })
  const rank = (row: SourceRow) => !row.enabled ? 2 : failing(row) ? 0 : 1
  return rows.sort((one, other) => rank(one) - rank(other)
    || (other.gave?.pushed || 0) - (one.gave?.pushed || 0) || (other.gave?.digest || 0) - (one.gave?.digest || 0)
    || (other.gave?.notable || 0) - (one.gave?.notable || 0) || one.name.localeCompare(other.name, 'zh-CN'))
}

export function failing({ enabled, state, gave }: SourceRow): boolean {
  return enabled && Boolean(gave?.failing_since || state?.outage_alerted || state?.consecutive_failures || ['invalid', 'degraded', 'stale'].includes(state?.runtime_status || ''))
}

export function sourceCondition(row: SourceRow): { text: string; tone: Tone } {
  const { enabled, state, gave } = row
  if (!enabled) return { text: '已停用', tone: 'neutral' }
  if (gave?.failing_since) return { text: `取不到，${relativeTime(gave.failing_since)}开始`, tone: 'negative' }
  if (state?.runtime_status === 'invalid') return { text: '设置有误', tone: 'negative' }
  if (failing(row)) return { text: '最近没取到，正在重试', tone: 'warning' }
  if (!state || ['starting', 'configured'].includes(state.runtime_status || '')) return { text: '等待第一次检查', tone: 'neutral' }
  return { text: '正常', tone: 'positive' }
}

export function contribution({ gave, source, state }: SourceRow): string {
  if (!gave) return (source?.kind || state?.kind) === 'host' ? '检查这台服务器，不收集新闻' : '还没有统计'
  if (!gave.collected) return '没有收到内容'
  return `收到 ${gave.collected} 条，重要 ${gave.notable}，进日报 ${gave.digest}，推送 ${gave.pushed}`
}

/** What deleting a source takes with it: rules made for it alone, not those it shares with others. */
export function deletionDetail(id: string, rules: ManagedRule[]): string {
  const touching = rules.filter((rule) => rule.source_ids.includes(id))
  const own = touching.filter((rule) => rule.source_ids.length === 1).length
  const shared = touching.length - own
  return ['以后不再从这里收集，已经收到的内容保留。', own ? '只为它设的通知规则一起删除。' : '', shared ? `它和其他来源共用的 ${shared} 条规则继续对其他来源有效。` : ''].join('')
}

export function catalogAccess(entry: NewsCatalogEntry): { label: string; tone: Tone } {
  if (entry.access_model === 'public') return { label: '公开', tone: 'positive' }
  if (entry.access_model === 'licensed') return { label: '需要授权', tone: 'warning' }
  if (entry.access_model === 'subscription') return { label: '订阅内容', tone: 'info' }
  return { label: '部分要订阅', tone: 'neutral' }
}
