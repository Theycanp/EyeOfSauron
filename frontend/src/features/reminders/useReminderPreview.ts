import { useEffect, useState } from 'react'
import { errorText } from '../../shared/api'
import { useConsole } from '../../shared/console'
import type { ReminderPreview } from '../../shared/types'

export type Reading = { state: 'empty' } | { state: 'reading' } | { state: 'understood'; preview: ReminderPreview } | { state: 'unclear'; reason: string }

/** What the server makes of the line being typed. `known` is a line whose meaning is already on the page. */
export function useReminderPreview(line: string, timezone: string, known: { line: string; preview: ReminderPreview } | null): Reading {
  const { api } = useConsole()
  const text = line.trim()
  const key = `${timezone}\n${text}`
  const [answer, setAnswer] = useState<{ key: string; reading: Reading } | null>(null)
  const given = known !== null && known.line === text
  useEffect(() => {
    if (!text || given) return
    let current = true
    const timer = window.setTimeout(() => {
      api.previewReminder(text, timezone)
        .then(({ preview }): Reading => ({ state: 'understood', preview }), (failure: unknown): Reading => ({ state: 'unclear', reason: errorText(failure) }))
        .then((reading) => { if (current) setAnswer({ key, reading }) }, () => undefined)
    }, 350)
    return () => { current = false; window.clearTimeout(timer) }
  }, [api, given, key, text, timezone])
  if (!text) return { state: 'empty' }
  if (given) return { state: 'understood', preview: known.preview }
  return answer?.key === key ? answer.reading : { state: 'reading' }
}
