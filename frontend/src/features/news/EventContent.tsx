import { ArrowUpRight, ChevronRight, CircleCheck, CircleHelp, MessagesSquare } from 'lucide-react'
import type { EventBrief, EventDetail, Verdict } from '../../shared/types'
import { hrefTo } from '../../shared/routes'
import { shortTime } from '../../shared/time'
import { Link } from '../../shared/ui/Link'
import { VerdictButtons } from '../../shared/ui/VerdictButtons'

const certainties: Record<EventBrief['certainty'], { text: string; icon: typeof CircleCheck }> = {
  confirmed: { text: '已经证实，不是传言', icon: CircleCheck },
  claimed: { text: '只有一方这么说，还没有得到证实', icon: CircleHelp },
  disputed: { text: '各方说法不一致，还在争议中', icon: MessagesSquare },
}

/** Everything known about one event below its headline; the same on its own page and behind a notification. */
export function EventContent({ event, reason, currentMessage, onVerdict }: {
  event: EventDetail
  /** Left out where the page has already said it. */
  reason?: string | null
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
    {certainty && <p className={`event-certainty ${brief.certainty}`}><certainty.icon size={17} />{certainty.text}</p>}
    {!brief && <p className="quiet-note">这件事还没有更详细的说明，下面是全部报道。</p>}
    <section className="event-block" aria-label="推送得对吗"><VerdictButtons eventKey={event.event_key} headline={headline} verdict={event.verdict} onChange={onVerdict} />
      {pushed.length > 0 ? <ul className="event-pushes">{pushed.map((push) => <li key={push.id}><Link href={hrefTo('messages', push.id)}>{shortTime(push.at)} 推送过{push.title === headline ? '' : `：${push.title}`}</Link></li>)}</ul>
        : !event.pushed.length && <p className="quiet-note">没有为这件事打断过你。</p>}</section>
    {brief && brief.developments.length > 0 && <section className="event-block" aria-label="新进展"><h2>新进展</h2>
      <ol className="developments">{brief.developments.map((item) => <li key={`${item.at}:${item.headline}`} className={item.change >= 3 ? 'major' : undefined}><time>{shortTime(item.at)}</time><strong>{item.headline}</strong>{item.text && item.text !== item.headline && <p>{item.text}</p>}</li>)}</ol></section>}
    {brief?.earlier && <Link className="event-earlier" href={hrefTo('news', brief.earlier.event_key)}><span><small>这件事的前情 · {shortTime(brief.earlier.at)}</small><strong>{brief.earlier.headline}</strong></span><ChevronRight size={18} /></Link>}
    <section className="event-block" aria-label="全部报道"><h2>全部报道<small>{event.reports.length} 篇</small></h2>
      <ul className="report-list">{event.reports.map((report) => <li key={`${report.url}:${report.published_at}`}><a href={report.url} target="_blank" rel="noreferrer">
        <small><b>{report.publisher}</b>{report.official && <span className="status-pill positive">官方</span>}<time>{shortTime(report.published_at)}</time></small>
        <span>{report.title}<ArrowUpRight size={15} /></span></a></li>)}</ul></section>
  </>
}
