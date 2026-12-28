import { useState } from 'react'
import { ArrowUpRight, ChevronRight, Flame } from 'lucide-react'
import type { EventDetail, Verdict } from '../../shared/types'
import { certainties } from '../../shared/certainty'
import { hrefTo } from '../../shared/routes'
import { shortTime } from '../../shared/time'
import { Link } from '../../shared/ui/Link'
import { VerdictButtons } from '../../shared/ui/VerdictButtons'

/** "推送过", or "续报过" for a message about what happened next; the headline only where it was another one. */
function pushWords(title: string, headline: string): string {
  const again = title.startsWith('续报：')
  const told = again ? title.slice(3) : title
  return `${again ? '续报' : '推送'}过${told === headline ? '' : `：${told}`}`
}

/** Everything known about one event below its headline; the same on its own page and behind a notification. */
export function EventContent({ event, reason, doubtTold = false, currentMessage, onVerdict }: {
  event: EventDetail
  /** Left out where the page has already said it. */
  reason?: string | null
  doubtTold?: boolean
  currentMessage?: number
  onVerdict: (verdict: Verdict | null) => void
}) {
  const { brief } = event
  const headline = brief?.headline || event.title
  const certainty = brief && certainties[brief.certainty]
  // The page behind a notification need not link to itself.
  const pushed = event.pushed.filter((push) => push.id !== currentMessage)
  return <>
    {reason && <p className="event-reason">{reason}</p>}
    {certainty && !doubtTold && <p className={`event-certainty ${brief.certainty}`}><certainty.icon size={17} />{certainty.text}</p>}
    {!brief && <p className="quiet-note">这件事还没有更详细的说明，下面是全部报道。</p>}
    <section className="event-block" aria-label="推送得对吗"><VerdictButtons eventKey={event.event_key} headline={headline} verdict={event.verdict} onChange={onVerdict} />
      {pushed.length > 0 ? <ul className="event-pushes">{pushed.map((push) => <li key={push.id}><Link href={hrefTo('messages', push.id)}>{shortTime(push.at)} {pushWords(push.title, headline)}</Link></li>)}</ul>
        : !event.pushed.length && <p className="quiet-note">没有为这件事打断过你。</p>}</section>
    {brief && brief.developments.length > 0 && <section className="event-block" aria-label="新进展"><h2>新进展</h2>
      <ol className="developments">{brief.developments.map((item) => <li key={`${item.at}:${item.headline}`} className={item.change >= 3 ? 'major' : undefined}><time>{shortTime(item.at)}</time><strong>{item.headline}</strong>{item.text && item.text !== item.headline && <p>{item.text}</p>}</li>)}</ol></section>}
    {brief?.earlier && <Link className="event-earlier" href={hrefTo('news', brief.earlier.event_key)}><span><small>这件事的前情 · {shortTime(brief.earlier.at)}</small><strong>{brief.earlier.headline}</strong></span><ChevronRight size={18} /></Link>}
    {event.talk && <section className="event-block event-talk" aria-label="大家在议论"><h2><Flame size={17} />大家在议论</h2>
      {event.talk.reason && <p>{event.talk.reason}</p>}<small>{event.talk.boards.map((board) => `${board.name} 第 ${board.rank}`).join(' · ')}</small></section>}
    <Reports reports={event.reports} />
  </>
}

const FIRST = 8

/** A long story gathers hundreds of reports; the first few say who carries it. */
function Reports({ reports }: { reports: EventDetail['reports'] }) {
  const [all, setAll] = useState(false)
  return <section className="event-block" aria-label="全部报道"><h2>全部报道<small>{reports.length} 篇</small></h2>
    <ul className="report-list">{(all ? reports : reports.slice(0, FIRST)).map((report, index) => <li key={`${report.url}:${index}`}><a href={report.url} target="_blank" rel="noreferrer">
      <small><b>{report.publisher}</b>{report.official && <span className="status-pill positive">官方</span>}<time>{shortTime(report.published_at)}</time></small>
      <span>{report.title}<ArrowUpRight size={15} /></span></a></li>)}</ul>
    {!all && reports.length > FIRST && <button className="button subtle" onClick={() => setAll(true)}>显示全部 {reports.length} 篇</button>}</section>
}
