import { useState, type ReactNode } from 'react'
import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react'
import type { DigestDates, DigestKind } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { Link } from '../../shared/ui/Link'
import { issueKey, issueName, kinds, monthWeeks, neighbours, pageName, pageOf, pagesOf, type Issue } from './issues'
import './issues.css'

/** Reports of every kind with their calendar beside them; on a phone it unfolds above them. Without the dates the reports still read. */
export function Issues({ kind, issue = null, children }: { kind: DigestKind; issue?: Issue | null; children: ReactNode }) {
  const { api } = useConsole()
  const dates = useResource('digest-dates', async () => (await api.digestDates()).dates, { fresh: 300 }).data
  const [open, setOpen] = useState(false)
  if (!dates || !Object.keys(dates).length) return children
  const { earlier, later } = issue ? neighbours(dates, issue) : { earlier: null, later: null }
  const published = kinds.filter(([id]) => dates[id]?.length)
  return <div className="issues">
    <nav className="issue-bar" aria-label="翻看往期">
      {published.length > 1 && !issue && <div className="segmented">{published.map(([id, label]) => <Link key={id} href={hrefTo('digests', null, { kind: id === 'daily' ? null : id })} aria-current={id === kind ? 'page' : undefined}>{label}</Link>)}</div>}
      {issue && <Turn to={earlier} back />}
      <button className="button subtle issue-open" aria-expanded={open} onClick={() => setOpen(!open)}><CalendarDays size={17} />选日期</button>
      {issue && <Turn to={later} />}
    </nav>
    <aside className={`panel issue-picker${open ? ' open' : ''}`} aria-label="选日期"><Picker key={kind} kind={kind} dates={dates} chosen={issue?.date} /></aside>
    <div className="issue-content">{children}</div>
  </div>
}

function Turn({ to, back = false }: { to: Issue | null; back?: boolean }) {
  const label = back ? '前一期' : '后一期'
  const content = back ? <><ChevronLeft size={17} />{label}</> : <>{label}<ChevronRight size={17} /></>
  return to ? <Link className="button subtle" href={hrefTo('digests', issueKey(to))} title={issueName(to)}>{content}</Link>
    : <span className="button subtle" aria-disabled="true">{content}</span>
}

function Picker({ kind, dates, chosen }: { kind: DigestKind; dates: DigestDates; chosen?: string }) {
  const pages = pagesOf(kind, dates)
  const [page, turn] = useState(chosen ? pageOf(kind, chosen) : pages[0]!)
  const place = pages.indexOf(page)
  const published = new Set(dates[kind])
  return <>
    {kind !== 'yearly' && <div className="picker-head">
      <button className="icon-button" aria-label="更早" disabled={place < 0 || place >= pages.length - 1} onClick={() => turn(pages[place + 1]!)}><ChevronLeft size={18} /></button>
      <select aria-label={kind === 'monthly' ? '年份' : '月份'} value={page} onChange={(event) => turn(event.target.value)}>{pages.map((id) => <option key={id} value={id}>{pageName(id)}</option>)}</select>
      <button className="icon-button" aria-label="更近" disabled={place <= 0} onClick={() => turn(pages[place - 1]!)}><ChevronRight size={18} /></button>
    </div>}
    {kind === 'daily' ? <Days month={page} published={published} chosen={chosen} />
      : kind === 'weekly' ? <Weeks month={page} published={published} chosen={chosen} />
        : <ul className="picker-list">{[...published].filter((date) => date.startsWith(page)).sort().map((date) => <li key={date}><IssueLink kind={kind} date={date} chosen={chosen}>{kind === 'monthly' ? `${Number(date.slice(5, 7))}月` : pageName(date.slice(0, 4))}</IssueLink></li>)}</ul>}
  </>
}

function IssueLink({ kind, date, chosen, children, className }: Issue & { chosen?: string; children: ReactNode; className?: string }) {
  return <Link className={className} href={hrefTo('digests', issueKey({ kind, date }))} aria-label={issueName({ kind, date })} aria-current={date === chosen ? 'page' : undefined}>{children}</Link>
}

const Weekdays = () => <div className="picker-week picker-names" aria-hidden="true">{[...'一二三四五六日'].map((day) => <span key={day}>{day}</span>)}</div>

function Days({ month, published, chosen }: { month: string; published: Set<string>; chosen?: string }) {
  return <><Weekdays />{monthWeeks(month).map((week) => <div className="picker-week" key={week[0]}>{week.map((date) => {
    if (!date.startsWith(month)) return <span key={date} />
    const day = Number(date.slice(8))
    return published.has(date) ? <IssueLink key={date} kind="daily" date={date} chosen={chosen}>{day}</IssueLink> : <span key={date}>{day}</span>
  })}</div>)}</>
}

/** A week is one thing to press. It stands in the month it ends in. */
function Weeks({ month, published, chosen }: { month: string; published: Set<string>; chosen?: string }) {
  return <><Weekdays />{monthWeeks(month).filter((week) => week[6]!.startsWith(month)).map((week) => {
    const days = week.map((date) => <span key={date} className={date.startsWith(month) ? undefined : 'other'}>{Number(date.slice(8))}</span>)
    return published.has(week[6]!) ? <IssueLink key={week[6]} className="picker-week" kind="weekly" date={week[6]!} chosen={chosen}>{days}</IssueLink>
      : <div className="picker-week" key={week[6]}>{days}</div>
  })}</>
}
