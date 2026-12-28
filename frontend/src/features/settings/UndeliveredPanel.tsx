import { useState } from 'react'
import { Ban, Inbox, RotateCcw, Trash2 } from 'lucide-react'
import { ApiError } from '../../shared/api'
import type { OutboxAlert } from '../../shared/types'
import { useAction, useConsole } from '../../shared/console'
import { useListing } from '../../shared/resource'
import { shortTime } from '../../shared/time'
import { ActionNote } from '../../shared/ui/ActionNote'
import { MoreButton } from '../../shared/ui/MoreButton'
import { ResourceView } from '../../shared/ui/ResourceView'

type View = 'dead' | 'pending'

/** Messages that never reached the phone, and those still on their way. */
export function UndeliveredPanel() {
  const { api, can, confirm } = useConsole()
  const [view, setView] = useState<View>('dead')
  const action = useAction()
  const listing = useListing<OutboxAlert, number>(`outbox:${view}`, async (before) => {
    const { alerts = [], pagination } = await api.outbox(view, before ?? undefined)
    const next = Number(pagination?.next_cursor)
    return { items: alerts, next: Number.isInteger(next) && next > 0 ? next : null }
  }, (alert) => alert.id)
  const locked = !can('operations:write') || action.busy !== null
  const run = (work: () => Promise<string>) => action.run(async () => {
    try { return await work() } finally { void listing.reload() }
  })
  const remove = async (alert: OutboxAlert) => {
    const { removed } = await api.mutate(`/api/outbox/${alert.id}`, 'DELETE')
    if (removed !== true) throw new ApiError('这条消息的状态刚刚变了，没有删除。列表已更新。', 409, 'invalid_state')
  }
  const again = (alert: OutboxAlert) => run(async () => { await api.mutate(`/api/outbox/${alert.id}/retry`, 'POST', {}); return '已重新排队，马上再发一次' })
  const stop = (alert: OutboxAlert) => run(async () => { await api.mutate(`/api/outbox/${alert.id}/cancel`, 'POST', {}); return '这条消息不会再发' })
  const discard = async (alert: OutboxAlert) => {
    if (await confirm({ kind: 'delete', title: `删除“${alert.title}”？`, detail: '删除后不能再重发，也不再出现在消息里。', confirmLabel: '删除' })) await run(async () => { await remove(alert); return '已删除' })
  }
  const discardAll = async (alerts: OutboxAlert[]) => {
    if (!await confirm({ kind: 'delete', title: `清除列出的 ${alerts.length} 条？`, detail: '它们都是没有送达的旧消息，清除后不能再重发。', confirmLabel: '全部清除' })) return
    await run(async () => { for (const alert of alerts) await remove(alert); return `已清除 ${alerts.length} 条` })
  }
  return <section className="panel outbox-panel" aria-label="没有送达的消息">
    <div className="panel-header"><div><h2><Inbox size={17} />没有送达的消息</h2><p>多半是通知服务当时不通。还有用的可以重发，过时的清掉。</p></div></div>
    <div className="outbox-toolbar"><div className="segmented" role="group" aria-label="消息状态">{([['dead', '没有送达'], ['pending', '等待发送']] as const).map(([value, label]) => <button type="button" key={value} aria-pressed={view === value} onClick={() => setView(value)}>{label}</button>)}</div>
      {view === 'dead' && (listing.data?.items.length || 0) > 1 && <button className="button subtle danger-text" disabled={locked} onClick={() => { void discardAll(listing.data?.items || []) }}><Trash2 size={16} />全部清除</button>}</div>
    <ActionNote action={action} />
    <ResourceView resource={listing}>{({ items }) => items.length ? <>
      <div className="outbox-list">{items.map((alert) => <article className="outbox-row" key={alert.id}>
        <div className="outbox-copy"><h3>{alert.title}</h3><p>{alert.message}</p>
          <small>{shortTime(alert.dead_at || alert.created_at)} · {alert.topic} · 试过 {Number(alert.attempts || 0)} 次{alert.last_error ? ` · ${alert.last_error}` : ''}</small></div>
        <div className="outbox-actions">{view === 'dead' ? <><button className="button subtle" disabled={locked} onClick={() => { void again(alert) }}><RotateCcw size={15} />重发</button><button className="icon-button danger" aria-label={`删除消息 ${alert.title}`} disabled={locked} onClick={() => { void discard(alert) }}><Trash2 size={16} /></button></>
          : <button className="button subtle danger-text" disabled={locked} onClick={() => { void stop(alert) }}><Ban size={15} />不发了</button>}</div>
      </article>)}</div>
      <MoreButton listing={listing} />
    </> : <div className="empty-compact"><Inbox size={21} /><span>{view === 'dead' ? '所有消息都送达了' : '没有等待发送的消息'}</span></div>}</ResourceView>
  </section>
}
