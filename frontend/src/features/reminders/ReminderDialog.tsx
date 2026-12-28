import { forwardRef, type Dispatch, type SetStateAction } from 'react'
import { Check, RefreshCw, X } from 'lucide-react'
import { shortTime } from '../../shared/time'
import { Modal } from '../../shared/ui/Modal'
import type { ReminderDraft } from './reminderModel'
import type { Reading } from './useReminderPreview'

interface ReminderDialogProps {
  draft: ReminderDraft
  setDraft: Dispatch<SetStateAction<ReminderDraft>>
  reading: Reading
  busy: boolean
  error: string
  dirty: boolean
  onClose: () => void
  onSubmit: () => void
}

/** One line in everyday words, and what was understood of it right below. */
export const ReminderDialog = forwardRef<HTMLDialogElement, ReminderDialogProps>(function ReminderDialog({ draft, setDraft, reading, busy, error, dirty, onClose, onSubmit }, ref) {
  const requestClose = () => {
    if (!dirty || window.confirm('放弃尚未保存的提醒修改？')) onClose()
  }
  const change = (patch: Partial<ReminderDraft>) => setDraft((current) => ({ ...current, ...patch }))
  return <Modal ref={ref} labelledBy="reminder-dialog-title" onRequestClose={requestClose}>
    <form className="modal-card" onSubmit={(event) => { event.preventDefault(); onSubmit() }}>
      <header className="modal-header"><h2 id="reminder-dialog-title">{draft.id ? '修改提醒' : '新建提醒'}</h2><button className="icon-button" type="button" aria-label="关闭提醒编辑" onClick={requestClose}><X size={19} /></button></header>
      <div className="modal-body">
        <label><span>什么时候，提醒什么</span><textarea value={draft.text} onChange={(event) => change({ text: event.target.value })} rows={2} maxLength={500} required placeholder="明天下午三点 选课" /></label>
        <Understood reading={reading} />
        <details className="inline-advanced"><summary>更多选项</summary><div className="advanced-fields">
          <label><span>详细内容（可以不填）</span><textarea value={draft.message} onChange={(event) => change({ message: event.target.value })} rows={3} maxLength={4096} placeholder="响的时候一起显示" /></label>
          <label className="switch-field"><input checked={draft.ackEnabled} onChange={(event) => change({ ackEnabled: event.target.checked })} type="checkbox" /><span><strong>需要确认收到</strong><small>没点“已收到”就会再提醒</small></span></label>
          {draft.ackEnabled && <fieldset><legend>没确认时</legend><div className="form-grid two">
            <label><span>隔几分钟再提醒</span><input type="number" min="1" max="43200" value={Math.round(draft.repeatIntervalSeconds / 60)} onChange={(event) => change({ repeatIntervalSeconds: Math.max(60, Number(event.target.value) * 60) })} required /></label>
            <label><span>最多几次</span><input type="number" min="0" max="100" value={draft.repeatMaxAttempts} onChange={(event) => change({ repeatMaxAttempts: Math.max(0, Number(event.target.value)) })} /><small>填 0 就一直提醒到确认为止</small></label></div></fieldset>}
          <div className="form-grid two"><label><span>响铃程度</span><select value={draft.priority} onChange={(event) => change({ priority: Number(event.target.value) })}><option value="2">不响</option><option value="3">普通</option><option value="4">高</option><option value="5">最高</option></select></label>
            <label><span>时区</span><input value={draft.timezone} onChange={(event) => change({ timezone: event.target.value })} list="timezone-list" required /></label></div>
        </div></details>
        {error && <p className="form-error" role="alert">{error}</p>}
      </div>
      <footer className="dialog-actions"><button className="button subtle" type="button" onClick={requestClose}>取消</button><button className="button primary" type="submit" disabled={busy || reading.state !== 'understood'}>{busy ? <RefreshCw className="spin" size={17} /> : <Check size={17} />}{draft.id ? '保存修改' : '创建提醒'}</button></footer>
    </form>
  </Modal>
})

function Understood({ reading }: { reading: Reading }) {
  if (reading.state === 'empty') return <p className="quiet-note">像说话一样写就行，例如“每周一 9 点 交周报”“农历八月十五 妈妈生日 提前三天”“半小时后 关火”。</p>
  if (reading.state === 'unclear') return <p className="reminder-reading unclear" role="status">{reading.reason}</p>
  if (reading.state === 'reading') return <p className="reminder-reading" role="status">…</p>
  const { title, schedule, next_times, note } = reading.preview
  return <div className="reminder-reading understood" role="status" aria-label="会这样提醒"><strong>{title}</strong><span>{schedule}</span>
    {next_times.length > 1 && <small>接下来：{next_times.map((at) => shortTime(at)).join('、')}</small>}{note && <small>{note}</small>}</div>
}
