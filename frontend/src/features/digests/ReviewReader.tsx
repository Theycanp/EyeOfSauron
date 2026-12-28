import { ChevronRight } from 'lucide-react'
import type { Review } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { shortTime } from '../../shared/time'
import { Link } from '../../shared/ui/Link'
import { ResourceView } from '../../shared/ui/ResourceView'
import { MarketGroups } from '../today/Markets'
import { Issues } from './IssuePicker'
import { issueName, type Issue } from './issues'

const names = { weekly: '周报', monthly: '月报' }

export function ReviewPage({ issue, reviewKey }: { issue: Issue; reviewKey: string }) {
  const { api } = useConsole()
  const review = useResource(`review:${reviewKey}`, async () => (await api.review(reviewKey)).review, { fresh: 300 })
  return <Issues kind={issue.kind} issue={issue}>
    <ResourceView resource={review} waiting="正在读取…">{(data) => <Reader review={data} issue={issue} />}</ResourceView>
  </Issues>
}

function Reader({ review, issue }: { review: Review; issue: Issue }) {
  return <article className="reader review-reader" aria-label={`${names[review.kind]}内容`}>
    <h2 className="reader-title">{issueName(issue)}</h2>
    <p className="reader-when">{names[review.kind]}，从 {review.event_count} 件较重要的事里看出来的，{shortTime(review.published_at)}写成</p>
    <p className="review-lead">{review.lead}</p>
    {review.points.map((point) => <Point key={point.title} point={point} evidence={review.evidence} />)}
    {review.watch.length > 0 && <section className="event-block" aria-label="接下来"><h2>接下来</h2>
      <ul className="agenda-list">{review.watch.map((item) => <li key={item.when + item.text}><time>{item.when}</time> <span>{item.text}</span></li>)}</ul></section>}
    {(review.market || review.prices.length > 0) && <section className="event-block" aria-label="行情"><h2>行情<small>和{review.kind === 'weekly' ? '上周末' : '上月底'}比</small></h2>
      {review.market && <p>{review.market}</p>}<MarketGroups groups={review.prices} span="day" /></section>}
    {!review.points.length && <section className="event-block" aria-label="最重要的事"><h2>最重要的事</h2><ul className="read-list panel">{review.events.map((event) => <li key={event.event_key}>
      <Link className="read-row" href={hrefTo('news', event.event_key)}><strong>{event.title}</strong><small><time>{shortTime(event.at)}</time>{event.publishers > 1 && <span>{event.publishers} 家媒体</span>}</small></Link></li>)}</ul></section>}
  </article>
}

/** A claim over a longer time shows what it rests on: dated headlines, each leading to its event. */
function Point({ point, evidence }: { point: Review['points'][number]; evidence: Review['evidence'] }) {
  const rests = point.refs.flatMap((ref) => evidence[ref] ? [evidence[ref]] : [])
  return <section className="review-point" aria-label={point.title}>
    <h3>{point.title}{point.kind && <span className="status-pill neutral">{point.kind}</span>}</h3>
    <p>{point.text}</p>
    {rests.length > 0 && <details><summary>依据 {rests.length} 件事</summary><ul>{rests.map((event) => <li key={event.event_key}>
      <Link href={hrefTo('news', event.event_key)}>{event.title}<ChevronRight size={14} /></Link>
      {event.reports.map(([at, publisher, title]) => <small key={`${at}${title}`}><time>{shortTime(at)}</time> {publisher}：{title}</small>)}</li>)}</ul></details>}
  </section>
}
