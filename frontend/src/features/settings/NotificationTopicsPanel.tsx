import { useState } from 'react'
import { BellOff, ExternalLink, Plus, Send, Trash2 } from 'lucide-react'
import type { NotificationCategory, NotificationPolicy } from '../../shared/types'
import { useAction, useConsole, useDraft } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { shortTime } from '../../shared/time'
import { ActionNote } from '../../shared/ui/ActionNote'
import { DraftActions } from '../../shared/ui/DraftActions'
import { Link } from '../../shared/ui/Link'
import { ResourceView } from '../../shared/ui/ResourceView'
import './notifications.css'

const categories: Array<[NotificationCategory, string]> = [
  ['news', '新闻与日报'], ['weather', '天气'], ['reminders', '提醒'], ['system', '系统运行'],
]
const deliveryLabels: Record<string, string> = { pending: '待发送', sending: '发送中', delivered: '已送达', dead: '没有送达', cancelled: '已取消' }

export function NotificationTopicsPanel() {
  const { api, can } = useConsole()
  const resource = useResource('notifications', () => api.notifications(), { every: 60 })
  const snapshot = resource.data
  const saved = useDraft<NotificationPolicy>(snapshot?.policy ?? null, snapshot?.revision ?? 0)
  const draft = saved.value
  const edit = saved.edit
  const action = useAction()
  const saving = useAction()
  const [testId, setTestId] = useState<number | null>(null)
  const [newTopic, setNewTopic] = useState('')
  const save = () => saving.run(async () => {
    if (!draft) return
    const result = await api.saveNotifications(draft, saved.revision)
    resource.change((current) => ({ ...current, policy: draft, revision: result.revision ?? current.revision }))
    saved.reset()
    return '通知设置已保存'
  })
  const test = (topic: string) => action.run(async () => {
    const result = await api.testNotificationTopic(topic)
    setTestId(result.alert_id)
    void resource.reload()
    return `已向 ${topic} 发出测试消息`
  })
  const unused = snapshot?.allowed_topics.filter(topic => !draft?.destinations.some(item => item.topic === topic)) || []
  const selectedNewTopic = unused.includes(newTopic) ? newTopic : unused[0] || ''
  const disabled = !can('settings:write') || action.busy !== null || saving.busy !== null
  const subscriptionLink = (topic: string) => {
    if (!snapshot?.base_url) return null
    try {
      const url = new URL(snapshot.base_url)
      if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) return null
      return `${snapshot.base_url.replace(/\/$/, '')}/${encodeURIComponent(topic)}`
    } catch { return null }
  }

  return <section className="panel settings-panel notification-topics" aria-label="通知主题">
    <div className="panel-header"><div><h2><Send size={17} />哪类消息发到哪里</h2><p>每个目的地是 ntfy 里的一个主题。</p></div></div>
    <div className="notification-body">
    <ActionNote action={action} />
    {testId && action.message && <Link className="notification-test-link" href={hrefTo('messages', testId)}>查看测试消息</Link>}
    <ResourceView resource={resource} waiting="正在读取通知主题…">{() => !draft ? null : <>
      <div className="notification-route-grid">{categories.map(([category, label]) => <label key={category}>
        <span>{label}{draft.routes[category] === null && <BellOff size={14} />}</span>
        <select aria-label={`${label}目的地`} value={draft.routes[category] ?? ''} disabled={disabled}
          onChange={event => edit({ ...draft, routes: { ...draft.routes, [category]: event.target.value || null } })}>
          <option value="">不推送</option>{draft.destinations.map(item => <option key={item.id} value={item.id}>{item.label} · {item.topic}</option>)}
        </select>
      </label>)}</div>
      <label className="notification-fallback"><span>其他消息</span><select aria-label="未分类消息目的地" value={draft.fallback} disabled={disabled} onChange={event => edit({ ...draft, fallback: event.target.value })}>{draft.destinations.map(item => <option key={item.id} value={item.id}>{item.label} · {item.topic}</option>)}</select></label>
      <div className="notification-destinations">{draft.destinations.map(item => {
        const status = snapshot?.topics.find(entry => entry.topic === item.topic)
        const referenced = draft.fallback === item.id || Object.values(draft.routes).includes(item.id)
        const link = subscriptionLink(item.topic)
        return <article className="notification-destination" key={item.id}>
          <div className="notification-topic-heading"><strong>{item.topic}</strong><span className={`status-pill ${status?.latest?.status === 'dead' ? 'negative' : status?.latest?.status === 'delivered' ? 'positive' : 'neutral'}`}>{status?.latest ? deliveryLabels[status.latest.status] || status.latest.status : '还没有发过'}</span></div>
          <div className="form-grid two"><label><span>名称</span><input aria-label={`${item.topic}名称`} maxLength={80} value={item.label} disabled={disabled} onChange={event => edit({ ...draft, destinations: draft.destinations.map(entry => entry.id === item.id ? { ...entry, label: event.target.value } : entry) })} /></label>
            <label><span>备注</span><input aria-label={`${item.topic}备注`} maxLength={300} value={item.description} disabled={disabled} onChange={event => edit({ ...draft, destinations: draft.destinations.map(entry => entry.id === item.id ? { ...entry, description: event.target.value } : entry) })} /></label></div>
          <div className="notification-topic-footer"><div><span>待发 {(status?.counts.pending || 0) + (status?.counts.sending || 0)} · 失败 {status?.counts.dead || 0}</span>{status?.latest && <small>最近消息 {shortTime(status.latest.created_at)}</small>}{status?.latest?.last_error && <small className="form-error">{status.latest.last_error}</small>}</div>
            <div className="row-actions">{link && <a className="button subtle" href={link} target="_blank" rel="noreferrer"><ExternalLink size={15} />订阅</a>}
              <button className="icon-button" title={`发送 ${item.topic} 测试`} aria-label={`发送 ${item.topic} 测试`} disabled={disabled} onClick={() => { void test(item.topic) }}><Send size={16} /></button>
              <button className="icon-button danger" title={referenced ? '先调整引用此主题的路由' : `删除 ${item.topic} 目的地`} aria-label={`删除 ${item.topic} 目的地`} disabled={disabled || referenced || draft.destinations.length === 1} onClick={() => edit({ ...draft, destinations: draft.destinations.filter(entry => entry.id !== item.id) })}><Trash2 size={16} /></button>
            </div>
          </div>
        </article>
      })}</div>
      {unused.length > 0 && <div className="notification-add"><select aria-label="新增目的地主题" value={selectedNewTopic} disabled={disabled} onChange={event => setNewTopic(event.target.value)}>{unused.map(topic => <option key={topic}>{topic}</option>)}</select><button className="button subtle" disabled={disabled || !selectedNewTopic} onClick={() => edit({ ...draft, destinations: [...draft.destinations, { id: `dest-${selectedNewTopic}`.slice(0, 64), topic: selectedNewTopic, label: selectedNewTopic, description: '' }] })}><Plus size={16} />新增目的地</button></div>}
      <DraftActions draft={saved} action={saving} label="保存通知设置" locked={!can('settings:write') || draft.destinations.some(item => !item.label.trim())} onSave={() => { void save() }} />
    </>}</ResourceView>
    </div>
  </section>
}
