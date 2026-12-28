import { forwardRef, useEffect, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import { BellRing, CalendarClock, Check, Pencil, Plus, RefreshCw, Trash2, X } from 'lucide-react'
import type { Reminder } from '../../shared/types'
import { useAction, useConsole, useUnsaved } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { navigate, useRoute } from '../../shared/router'
import { relativeTime, shortTime } from '../../shared/time'
import { reminderBucket } from '../../shared/utils'
import { ActionNote } from '../../shared/ui/ActionNote'
import { Modal } from '../../shared/ui/Modal'
import { ResourceView } from '../../shared/ui/ResourceView'
import { emptyReminderDraft, reminderDraft, reminderPayload, type ReminderDraft, type ReminderFilter } from './reminderModel'

const filters: Array<[ReminderFilter, string]> = [['active', '进行中'], ['paused', '已暂停'], ['completed', '已完成']]

export function RemindersPage() {
  const { api, can, confirm } = useConsole()
  const { query } = useRoute()
  const occurrence = Number(query.get('occurrence')) || null
  const reminders = useResource('reminders', async () => (await api.reminders()).reminders || [])
  const [filter, setFilter] = useState<ReminderFilter>('active')
  const [form, setForm] = useState<ReminderDraft>(emptyReminderDraft)
  // "新建提醒" on the first page leads here with the form open.
  const asked = query.get('new') !== null
  // What the form held when it was opened; empty while it is closed.
  const [opened, setOpened] = useState(() => asked ? JSON.stringify(form) : '')
  const dirty = opened !== '' && opened !== JSON.stringify(form)
  useUnsaved(dirty)
  const dialog = useRef<HTMLDialogElement>(null)
  const action = useAction()
  const locked = !can('reminders:write') || action.busy !== null

  const open = (item?: Reminder) => {
    const draft = item ? reminderDraft(item) : emptyReminderDraft()
    setForm(draft)
    setOpened(JSON.stringify(draft))
    dialog.current?.showModal()
  }
  const close = () => { dialog.current?.close(); setOpened('') }
  useEffect(() => {
    if (!asked) return
    dialog.current?.showModal()
    navigate(hrefTo('reminders'), { replace: true })
  }, [asked])

  const change = (work: () => Promise<unknown>, done: string) => action.run(async () => { await work(); await reminders.reload(); return done })
  const save = async () => {
    if (await change(() => api.mutate('/api/reminders', 'POST', reminderPayload(form)), form.id ? '提醒已更新' : '提醒已创建')) close()
  }
  const remove = async (item: Reminder) => {
    if (await confirm({ kind: 'delete', title: `删除“${item.title}”？`, detail: '以后不会再提醒；已经发到手机上的消息不受影响。', confirmLabel: '删除' })) {
      await change(() => api.mutate(`/api/reminders/${encodeURIComponent(item.id)}`, 'DELETE'), '提醒已删除')
    }
  }
  return <>
    {occurrence && <OccurrenceNotice key={occurrence} id={occurrence} />}
    <div className="page-tools"><div className="segmented" role="group" aria-label="提醒状态">{filters.map(([value, label]) => <button key={value} aria-pressed={filter === value} onClick={() => setFilter(value)}>{label}</button>)}</div>
      <button className="button primary" disabled={!can('reminders:write')} onClick={() => open()}><Plus size={18} />新建提醒</button></div>
    <ActionNote action={action} />
    <ResourceView resource={reminders} waiting="正在读取提醒…">{(all) => {
      const shown = all.filter((item) => reminderBucket(item) === filter)
      return shown.length ? <section className="panel reminder-list">{shown.map((item) => <article key={item.id} className="reminder-row">
        <div className="reminder-copy"><h3>{item.title}</h3>{item.message !== item.title && <p>{item.message}</p>}
          <small><CalendarClock size={15} />{item.schedule_kind === 'daily' ? `每天 ${item.daily_time}` : shortTime(item.run_at)}{filter === 'active' && item.next_run_at ? <span>{relativeTime(item.next_run_at)}</span> : null}{item.ack_enabled ? <span>没确认会重复</span> : null}</small></div>
        <div className="row-actions"><button className="icon-button" aria-label={`编辑提醒 ${item.title}`} disabled={locked} onClick={() => open(item)}><Pencil size={17} /></button>{filter !== 'completed' && <button className="button subtle" disabled={locked} onClick={() => { void change(() => api.mutate(`/api/reminders/${encodeURIComponent(item.id)}/${item.enabled ? 'disable' : 'enable'}`, 'POST', {}), item.enabled ? '提醒已暂停' : '提醒已启用') }}>{item.enabled ? '暂停' : '启用'}</button>}<button className="icon-button danger" aria-label={`删除提醒 ${item.title}`} disabled={locked} onClick={() => { void remove(item) }}><Trash2 size={17} /></button></div>
      </article>)}</section> : <section className="empty-state"><div className="empty-icon"><BellRing size={29} /></div><h3>{filter === 'active' ? '没有进行中的提醒' : filter === 'paused' ? '没有暂停的提醒' : '没有已完成的提醒'}</h3><p>需要记住的事写在这里，到时间会发到手机上。</p></section>
    }}</ResourceView>
    <ReminderDialog ref={dialog} draft={form} setDraft={setForm} busy={action.busy !== null} error={action.error} dirty={dirty} onClose={close} onSubmit={() => { void save() }} />
  </>
}

/** The reminder a notification was about, with the button that stops its repeats. */
function OccurrenceNotice({ id }: { id: number }) {
  const { api, can } = useConsole()
  const notice = useResource(`occurrence:${id}`, async () => (await api.reminderOccurrence(id)).occurrence)
  const action = useAction()
  const acknowledge = () => action.run(async () => {
    await api.mutate(`/api/reminders/occurrences/${id}/acknowledge`, 'POST', {})
    notice.change((current) => ({ ...current, acknowledged_at: Math.floor(Date.now() / 1000) }))
    return '已确认，不会再重复提醒'
  })
  return <section className="occurrence" aria-label="这次提醒"><ResourceView resource={notice} waiting="正在读取这次提醒…">{(occurrence) => <>
    <h2>{occurrence.title}</h2>{occurrence.message !== occurrence.title && <p className="reader-text">{occurrence.message}</p>}
    <small>{shortTime(occurrence.scheduled_for)} 的提醒{occurrence.acknowledged_at ? `，已于 ${shortTime(occurrence.acknowledged_at)} 确认` : ''}</small>
    <ActionNote action={action} />
    {occurrence.ack_enabled && !occurrence.acknowledged_at && <button className="button primary wide" disabled={action.busy !== null || !can('reminders:write')} onClick={() => { void acknowledge() }}><Check size={18} />已收到</button>}
  </>}</ResourceView></section>
}

interface ReminderDialogProps {
  draft: ReminderDraft
  setDraft: Dispatch<SetStateAction<ReminderDraft>>
  busy: boolean
  error: string
  dirty: boolean
  onClose: () => void
  onSubmit: () => void
}

const change = (setDraft: Dispatch<SetStateAction<ReminderDraft>>, key: keyof ReminderDraft) => (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => {
  const value = event.target instanceof HTMLInputElement && event.target.type === 'checkbox' ? event.target.checked : event.target.value
  setDraft((current) => ({ ...current, [key]: value }))
}

export const ReminderDialog = forwardRef<HTMLDialogElement, ReminderDialogProps>(function ReminderDialog({ draft, setDraft, busy, error, dirty, onClose, onSubmit }, ref) {
  const requestClose = () => {
    if (!dirty || window.confirm('放弃尚未保存的提醒修改？')) onClose()
  }
  return <Modal ref={ref} labelledBy="reminder-dialog-title" onRequestClose={requestClose}>
    <form className="modal-card" onSubmit={(event) => { event.preventDefault(); onSubmit() }}>
      <header className="modal-header"><h2 id="reminder-dialog-title">{draft.id ? '修改提醒' : '新建提醒'}</h2><button className="icon-button" type="button" aria-label="关闭提醒编辑" onClick={requestClose}><X size={19} /></button></header>
      <div className="modal-body">
        <label><span>提醒内容</span><textarea value={draft.message} onChange={change(setDraft, 'message')} rows={3} maxLength={4096} required placeholder="到时间要告诉你什么" /></label>
        <label><span>什么时候</span><select aria-label="发送方式" value={draft.scheduleKind} onChange={change(setDraft, 'scheduleKind')}><option value="once">指定日期时间</option><option value="after" disabled={Boolean(draft.id)}>多久以后</option><option value="daily">每天固定时间</option></select></label>
        {draft.scheduleKind === 'once' && <label><span>发送时间</span><input value={draft.runAtLocal} onChange={change(setDraft, 'runAtLocal')} type="datetime-local" required /></label>}
        {draft.scheduleKind === 'after' && <div className="form-grid two"><label><span>等待时长</span><input value={draft.delayValue} onChange={(event) => setDraft((current) => ({ ...current, delayValue: Number(event.target.value) }))} type="number" min="1" required /></label><label><span>单位</span><select value={draft.delayUnit} onChange={(event) => setDraft((current) => ({ ...current, delayUnit: Number(event.target.value) }))}><option value="60">分钟</option><option value="3600">小时</option><option value="86400">天</option></select></label></div>}
        {draft.scheduleKind === 'daily' && <div className="form-grid two"><label><span>每天时间</span><input value={draft.dailyTime} onChange={change(setDraft, 'dailyTime')} type="time" required /></label><label><span>时区</span><input value={draft.timezone} onChange={change(setDraft, 'timezone')} list="timezone-list" required /></label></div>}
        <label><span>标题（可以不填）</span><input value={draft.title} onChange={change(setDraft, 'title')} maxLength={128} placeholder="不填就用内容的第一行" /></label>
        <div className="form-grid two"><label><span>通知优先级</span><select value={draft.priority} onChange={(event) => setDraft((current) => ({ ...current, priority: Number(event.target.value) }))}><option value="2">低</option><option value="3">普通</option><option value="4">高</option><option value="5">最高</option></select></label><label className="switch-field"><input checked={draft.enabled} onChange={change(setDraft, 'enabled')} type="checkbox" /><span><strong>保存后启用</strong><small>暂停后仍保留配置</small></span></label></div>
        <section className="form-section reminder-ack-section"><label className="switch-field"><input checked={draft.ackEnabled} onChange={change(setDraft, 'ackEnabled')} type="checkbox" /><span><strong>需要确认收到</strong><small>没点“已收到”就会再提醒。</small></span></label>{draft.ackEnabled && <fieldset className="reminder-repeat-fields"><legend>没确认时</legend><small className="reminder-repeat-note">重复次数填 0 就一直提醒到确认为止。</small><div className="form-grid two"><label><span>重复间隔（分钟）</span><input type="number" min="1" max="43200" value={Math.round(draft.repeatIntervalSeconds / 60)} onChange={(event) => setDraft((current) => ({ ...current, repeatIntervalSeconds: Math.max(60, Number(event.target.value) * 60) }))} required /></label><label><span>重复次数</span><input type="number" min="0" max="100" value={draft.repeatMaxAttempts} onChange={(event) => setDraft((current) => ({ ...current, repeatMaxAttempts: Math.max(0, Number(event.target.value)) }))} /></label></div></fieldset>}</section>
        {error && <p className="form-error" role="alert">{error}</p>}
      </div>
      <footer className="dialog-actions"><button className="button subtle" type="button" onClick={requestClose}>取消</button><button className="button primary" type="submit" disabled={busy}>{busy ? <RefreshCw className="spin" size={17} /> : <Check size={17} />}{draft.id ? '保存修改' : '创建提醒'}</button></footer>
    </form>
  </Modal>
})
