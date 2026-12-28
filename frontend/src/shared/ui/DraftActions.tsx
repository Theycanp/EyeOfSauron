import { RefreshCw, Save } from 'lucide-react'
import type { Action, Draft } from '../console'
import { ActionNote } from './ActionNote'

/** The end of every settings form: what happened, a warning about somebody else's change, and the buttons. */
export function DraftActions({ draft, action, label, locked, onSave }: { draft: Pick<Draft<unknown>, 'dirty' | 'conflict' | 'reset'>; action: Action; label: string; locked: boolean; onSave: () => void }) {
  const busy = action.busy !== null
  return <div className="draft-actions">
    <ActionNote action={action} />
    {draft.conflict && <p className="form-error" role="alert">这些设置刚在别处改过，直接保存会被拒绝。请放弃修改后重新调整。</p>}
    <div className="dialog-actions">{draft.dirty && <button className="button subtle" type="button" disabled={busy} onClick={draft.reset}>放弃修改</button>}
      <button className="button primary" type="button" disabled={locked || busy || !draft.dirty} onClick={onSave}>{busy ? <RefreshCw className="spin" size={16} /> : <Save size={16} />}{label}</button></div>
  </div>
}
