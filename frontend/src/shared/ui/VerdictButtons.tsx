import { ThumbsDown, ThumbsUp } from 'lucide-react'
import type { Verdict } from '../types'
import { useAction, useConsole } from '../console'
import { ActionNote } from './ActionNote'

/** 该推 / 不该推; pressing the chosen one again takes it back. */
export function VerdictButtons({ eventKey, headline, verdict, onChange }: { eventKey: string; headline: string; verdict: Verdict | null; onChange: (verdict: Verdict | null) => void }) {
  const { api, can } = useConsole()
  const action = useAction()
  const judge = (chosen: Verdict) => action.run(async () => {
    const next = verdict === chosen ? null : chosen
    await api.eventFeedback(eventKey, next)
    onChange(next)
  })
  if (!can('events:write')) return null
  const button = (value: Verdict, label: string, Icon: typeof ThumbsUp) => <button className="button subtle verdict" aria-label={`${label}：${headline}`} aria-pressed={verdict === value} disabled={action.busy !== null} onClick={() => { void judge(value) }}><Icon size={16} />{label}</button>
  return <div className="verdict-buttons">{button('push', '该推', ThumbsUp)}{button('no_push', '不该推', ThumbsDown)}<ActionNote action={action} /></div>
}
