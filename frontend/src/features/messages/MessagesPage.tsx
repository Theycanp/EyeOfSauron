import { useEffect, useRef, useState } from 'react'
import { Inbox, Search } from 'lucide-react'
import type { Message } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useListing } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { navigate, useRoute } from '../../shared/router'
import { dayHeading } from '../../shared/time'
import { MoreButton } from '../../shared/ui/MoreButton'
import { ResourceView } from '../../shared/ui/ResourceView'
import { MessageRow } from './MessageRow'
import { categories } from './messageModel'

const clock = (epoch: number) => new Date(epoch * 1000).toTimeString().slice(0, 5)

function byDay(messages: Message[]): Array<{ day: string; messages: Message[] }> {
  const days: Array<{ day: string; messages: Message[] }> = []
  for (const message of messages) {
    const day = dayHeading(message.delivered_at || message.created_at)
    const last = days.at(-1)
    if (last?.day === day) last.messages.push(message)
    else days.push({ day, messages: [message] })
  }
  return days
}

export function MessagesPage() {
  const { api } = useConsole()
  const { query } = useRoute()
  const category = query.get('category') || ''
  const search = query.get('q') || ''
  // What is being typed; the address takes over once the search has started.
  const [typed, setTyped] = useState<string | null>(null)
  const pause = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(pause.current), [])
  const show = (next: { category?: string; q?: string }) => navigate(hrefTo('messages', null, { category, q: search, ...next }), { replace: true })
  const type = (value: string) => {
    setTyped(value)
    window.clearTimeout(pause.current)
    pause.current = window.setTimeout(() => { show({ q: value.trim() }); setTyped(null) }, 400)
  }
  const listing = useListing<Message, number>(`messages:${category}:${search}`, async (before) => {
    const page = await api.messages({ category, query: search, before })
    return { items: page.items, next: page.next_before, total: page.total }
  }, (message) => message.id)
  return <>
    <div className="message-tools">
      <div className="search-field"><Search size={17} /><input type="search" aria-label="搜索消息" placeholder="搜索标题和内容" value={typed ?? search} onChange={(event) => type(event.target.value)} /></div>
      <div className="segmented" role="group" aria-label="消息种类">{categories.map(([value, label]) => <button key={value} aria-pressed={category === value} onClick={() => show({ category: value })}>{label}</button>)}</div>
    </div>
    <ResourceView resource={listing} waiting="正在读取消息…">{({ items, total }) => items.length ? <>
      {total !== null && <p className="result-count">共 {total} 条</p>}
      {byDay(items).map(({ day, messages }) => <section key={day} aria-label={day}><h2 className="day-heading">{day}</h2><ul className="read-list panel">{messages.map((message) => <MessageRow key={message.id} message={message} clock={clock} />)}</ul></section>)}
      <MoreButton listing={listing} />
    </> : <section className="empty-state"><div className="empty-icon"><Inbox size={29} /></div><h3>{search || category ? '没有符合的消息' : '还没有发过消息'}</h3><p>{search || category ? '换个词，或者看全部种类。' : '发到手机上的每一条都会留在这里。'}</p></section>}</ResourceView>
  </>
}
