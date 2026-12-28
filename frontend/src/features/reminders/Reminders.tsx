import { useEffect, useRef, useState } from 'react'
import { BellRing, CalendarClock, Check, Pencil, Plus, Trash2 } from 'lucide-react'
import type { OpenOccurrence, Reminder, ReminderPreview } from '../../shared/types'
import { useAction, useConsole, useUnsaved } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { navigate, useRoute } from '../../shared/router'
import { relativeTime, shortTime } from '../../shared/time'
import { reminderBucket } from '../../shared/utils'
import { ActionNote } from '../../shared/ui/ActionNote'
import { ResourceView } from '../../shared/ui/ResourceView'
import { ReminderDialog } from './ReminderDialog'
import { emptyReminderDraft, reminderDraft, reminderName, reminderPayload, reminderText, type ReminderDraft, type ReminderFilter } from './reminderModel'
import { useReminderPreview } from './useReminderPreview'

const filters: Array<[ReminderFilter, string]> = [['active', '进行中'], ['paused', '已暂停'], ['completed', '已完成']]

export function RemindersPage() {
  const { api, can, confirm } = useConsole()
  const { query } = useRoute()
  const occurrence = Number(query.get('occurrence')) || null
  const reminders = useResource('reminders', async () => { const { reminders: all = [], open: waiting = [] } = await api.reminders(); return { all, waiting } })
  const [filter, setFilter] = useState<ReminderFilter>('active')
  const [form, setForm] = useState<ReminderDraft>(emptyReminderDraft)
  // "新建提醒" on the first page leads here with the form open.
  const asked = query.get('new') !== null
  // What the form held when it was opened; empty while it is closed.
  const [opened, setOpened] = useState(() => asked ? JSON.stringify(form) : '')
  const dirty = opened !== '' && opened !== JSON.stringify(form)
  useUnsaved(dirty)
  // The line of the reminder being changed needs no reading: its rule is known.
  const [known, setKnown] = useState<{ line: string; preview: ReminderPreview } | null>(null)
  const reading = useReminderPreview(form.text, form.timezone, known)
  const dialog = useRef<HTMLDialogElement>(null)
  const action = useAction()
  const locked = !can('reminders:write') || action.busy !== null

  const open = (item?: Reminder) => {
    const draft = item ? reminderDraft(item) : emptyReminderDraft()
    setForm(draft)
    setOpened(JSON.stringify(draft))
    setKnown(item ? { line: draft.text, preview: { title: reminderName(item), rule: item.rule, schedule: item.schedule, next_times: item.next_times, note: '' } } : null)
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
    const text = form.text.trim()
    const saved = await change(async () => {
      // "半小时后" counts from now, not from when it was typed.
      const { title, rule } = known?.line === text ? known.preview : (await api.previewReminder(text, form.timezone)).preview
      await api.mutate('/api/reminders', 'POST', reminderPayload(form, { title, rule }))
    }, form.id ? '提醒已更新' : '提醒已创建')
    if (saved) close()
  }
  const acknowledge = (item: OpenOccurrence) => change(() => api.mutate(`/api/reminders/occurrences/${item.id}/acknowledge`, 'POST', {}), `“${reminderName(item)}”已确认`)
  const remove = async (item: Reminder) => {
    if (await confirm({ kind: 'delete', title: `删除“${reminderName(item)}”？`, detail: '以后不会再提醒；已经发到手机上的消息不受影响。', confirmLabel: '删除' })) {
      await change(() => api.mutate(`/api/reminders/${encodeURIComponent(item.id)}`, 'DELETE'), '提醒已删除')
    }
  }
  return <>
    {occurrence && <OccurrenceNotice key={occurrence} id={occurrence} />}
    <div className="page-tools"><div className="segmented" role="group" aria-label="提醒状态">{filters.map(([value, label]) => <button key={value} aria-pressed={filter === value} onClick={() => setFilter(value)}>{label}</button>)}</div>
      <button className="button primary" disabled={!can('reminders:write')} onClick={() => open()}><Plus size={18} />新建提醒</button></div>
    <ActionNote action={action} />
    <ResourceView resource={reminders} waiting="正在读取提醒…">{({ all, waiting }) => {
      const unanswered = waiting.filter((item) => item.id !== occurrence)
      const shown = all.filter((item) => reminderBucket(item) === filter)
      return <>{unanswered.length > 0 && <section className="panel waiting" aria-label="响过还没确认">{unanswered.map((item) => <article key={item.id} className="reminder-row">
        <div className="reminder-copy"><h3>{reminderName(item)}</h3><small>{shortTime(item.scheduled_for)} 响过{item.snoozed_until ? `，推迟到 ${shortTime(item.snoozed_until)}` : item.next_repeat_at ? `，${shortTime(item.next_repeat_at)} 再提醒` : ''}</small></div>
        <button className="button primary" disabled={locked} aria-label={`已收到：${reminderName(item)}`} onClick={() => { void acknowledge(item) }}><Check size={17} />已收到</button></article>)}</section>}
      {shown.length ? <section className="panel reminder-list" aria-label="提醒">{shown.map((item) => <article key={item.id} className="reminder-row">
        <div className="reminder-copy"><h3>{reminderName(item)}</h3>{reminderText(item) && <p>{reminderText(item)}</p>}
          <small><CalendarClock size={15} />{item.schedule}{filter === 'active' && item.next_times[0] ? <span>{relativeTime(item.next_times[0])}</span> : null}{item.ack_enabled ? <span>没确认会重复</span> : null}</small></div>
        <div className="row-actions"><button className="icon-button" aria-label={`编辑提醒 ${reminderName(item)}`} disabled={locked} onClick={() => open(item)}><Pencil size={17} /></button>{filter !== 'completed' && <button className="button subtle" disabled={locked} onClick={() => { void change(() => api.mutate(`/api/reminders/${encodeURIComponent(item.id)}/${item.enabled ? 'disable' : 'enable'}`, 'POST', {}), item.enabled ? '提醒已暂停' : '提醒已启用') }}>{item.enabled ? '暂停' : '启用'}</button>}<button className="icon-button danger" aria-label={`删除提醒 ${reminderName(item)}`} disabled={locked} onClick={() => { void remove(item) }}><Trash2 size={17} /></button></div>
      </article>)}</section> : <section className="empty-state"><div className="empty-icon"><BellRing size={29} /></div><h3>{filter === 'active' ? '没有进行中的提醒' : filter === 'paused' ? '没有暂停的提醒' : '没有已完成的提醒'}</h3><p>需要记住的事写在这里，到时间会发到手机上。</p></section>}</>
    }}</ResourceView>
    <ReminderDialog ref={dialog} draft={form} setDraft={setForm} reading={reading} busy={action.busy !== null} error={action.error} dirty={dirty} onClose={close} onSubmit={() => { void save() }} />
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
    <h2>{reminderName(occurrence)}</h2>{occurrence.message !== reminderName(occurrence) && <p className="reader-text">{occurrence.message}</p>}
    <small>{shortTime(occurrence.scheduled_for)} 的提醒{occurrence.acknowledged_at ? `，已于 ${shortTime(occurrence.acknowledged_at)} 确认` : ''}</small>
    <ActionNote action={action} />
    {occurrence.ack_enabled && !occurrence.acknowledged_at && <button className="button primary wide" disabled={action.busy !== null || !can('reminders:write')} onClick={() => { void acknowledge() }}><Check size={18} />已收到</button>}
  </>}</ResourceView></section>
}
