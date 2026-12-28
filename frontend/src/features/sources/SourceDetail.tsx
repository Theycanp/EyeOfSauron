import { Pencil, Trash2 } from 'lucide-react'
import type { SourceHealth } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { shortTime } from '../../shared/time'
import { ResourceView } from '../../shared/ui/ResourceView'
import { contribution, sourceCondition, type SourceRow } from './sourceModel'

const percent = (value: number | null) => value === null ? '还没有' : `${(value * 100).toFixed(1)}%`

/** One source: is it working, what does it give, and the buttons to change it. The page behind "来源取不到了". */
export function SourceDetail({ row, days, busy, onEdit, onToggle, onDelete }: { row: SourceRow; days: number; busy: boolean; onEdit: () => void; onToggle: () => void; onDelete: () => void }) {
  const { api, can } = useConsole()
  const health = useResource(`source:${row.id}`, async () => (await api.sourceHealth(row.id)).health)
  const condition = sourceCondition(row)
  const locked = busy || !can('sources:write')
  return <article className="reader" aria-label={`来源 ${row.name}`}>
    <h2 className="reader-title">{row.name}</h2>
    <p className="reader-when">{row.section}<span className={`status-pill ${condition.tone}`}>{condition.text}</span></p>
    <p className="reader-text">{row.gave ? `最近 ${days} 天` : ''}{contribution(row)}。{row.gave?.last_item_at ? `最近一条在 ${shortTime(row.gave.last_item_at)}。` : ''}</p>
    {row.source ? <div className="row-actions"><button className="button subtle" disabled={locked} onClick={onEdit}><Pencil size={16} />修改</button><button className="button subtle" disabled={locked} onClick={onToggle}>{row.enabled ? '停用' : '启用'}</button><button className="button subtle danger-text" disabled={locked} onClick={onDelete}><Trash2 size={16} />删除</button></div>
      : <p className="quiet-note">这是安装时自带的来源，不在这里修改。</p>}
    <ResourceView resource={health} waiting="正在读取采集情况…">{(data) => <Health health={data} />}</ResourceView>
  </article>
}

function Health({ health: { current, polling, evidence } }: { health: SourceHealth }) {
  const waiting = (evidence.content_jobs.pending || 0) + (evidence.content_jobs.retry || 0) + (evidence.content_jobs.leased || 0)
  const facts: Array<[string, string]> = [
    ['最近一次成功', current.last_success_at ? shortTime(current.last_success_at) : '还没有'],
    ['连续失败', `${current.consecutive_failures || 0} 次`],
    ['一共检查', `${polling.attempts} 次，成功 ${percent(polling.success_rate)}`],
    ['最近 24 小时', `${evidence.observations_24h} 条`],
    ['最近 7 天', `${evidence.observations_7d} 条，其中 ${evidence.with_full_text} 条有全文`],
    ...(waiting ? [['还在取全文', `${waiting} 条`] as [string, string]] : []),
    ...(evidence.content_jobs.dead ? [['取不到全文', `${evidence.content_jobs.dead} 条，多半是原网站不允许；标题和摘要不受影响`] as [string, string]] : []),
  ]
  return <section className="panel facts" aria-label="采集情况"><dl>{facts.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
    {(current.last_error || current.runtime_error) && Number(current.consecutive_failures || 0) + Number(Boolean(current.runtime_error)) > 0 && <p className="technical-detail">错误信息：{current.last_error || current.runtime_error}</p>}</section>
}
