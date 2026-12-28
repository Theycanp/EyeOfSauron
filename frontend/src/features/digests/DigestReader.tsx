import { ArrowUpRight, ShieldCheck } from 'lucide-react'
import type { DigestDetail, DigestItem, NewsSection } from '../../shared/types'
import { certainties } from '../../shared/certainty'
import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { shortTime } from '../../shared/time'
import { DigestText } from '../../shared/ui/DigestText'
import { Link } from '../../shared/ui/Link'
import { ResourceView } from '../../shared/ui/ResourceView'
import { SocialTopicList } from '../social/SocialTopicList'
import { representativeReports, type ReportView } from './digestModel'
import { Issues } from './IssuePicker'
import { issueName, parseIssue } from './issues'
import { ReviewPage } from './ReviewReader'

const tierLabels: Record<ReportView['tier'], string> = { primary: '官方', secondary: '媒体', social: '社交平台' }
const relationLabels: Record<string, string> = { corroborates: '同样报道', contradicts: '说法不同', updates: '后续', context: '背景' }

/** One address for every kind of report; a week and a month are written and read in another way than a day. */
export function DigestPage({ digestKey }: { digestKey: string }) {
  const issue = parseIssue(digestKey)
  return issue && issue.kind !== 'daily' ? <ReviewPage issue={issue} reviewKey={digestKey} /> : <DailyPage digestKey={digestKey} />
}

function DailyPage({ digestKey }: { digestKey: string }) {
  const { api } = useConsole()
  const digest = useResource(`digest:${digestKey}`, async () => (await api.digest(digestKey)).digest, { fresh: 300 })
  return <Issues kind="daily" issue={parseIssue(digestKey)}>
    <ResourceView resource={digest} waiting="正在读取…">{(data) => <Reader digest={data} />}</ResourceView>
  </Issues>
}

function Reader({ digest }: { digest: DigestDetail }) {
  const items = digest.items || []
  const coverage = digest.coverage || []
  // Numbers stay those of the whole digest: the summary cites them.
  const numbered = items.map((item, index) => ({ item, number: index + 1 }))
  const sections = (Object.entries({ news: '要闻', markets: '财经', technology: '科技' }) as [NewsSection, string][])
    .map(([id, label]) => ({ id, label, items: numbered.filter(({ item }) => (item.section || 'news') === id) }))
    .filter((section) => section.items.length > 0)
  const working = coverage.filter((item) => ['covered', 'quiet', 'ok', 'healthy'].includes(item.status)).length
  const issue = parseIssue(digest.digest_key)
  return <article className="reader digest-reader" aria-label="日报内容">
    <h2 className="reader-title">{issue ? issueName(issue) : digest.title}</h2>
    <p className="reader-when">{shortTime(digest.period_end)} 截止，{digest.item_count} 条重点，{digest.source_count} 个来源</p>
    {digest.summary && <DigestText text={digest.summary} entries={items.length} />}
    {sections.map((section) => <section className="digest-section" key={section.id} aria-label={section.label}><h2>{section.label}<small>{section.items.length} 条</small></h2>
      <ol className="digest-items">{section.items.map(({ item, number }) => <Item key={item.event_key || item.cluster_key} item={item} number={number} />)}</ol></section>)}
    {(digest.social?.length || 0) > 0 && <section className="digest-section" aria-label="社会热点"><h2>社会热点<small>大家在关注的，不代表最重要</small></h2><SocialTopicList topics={digest.social || []} /></section>}
    {coverage.length > 0 && <p className="quiet-note"><ShieldCheck size={15} />{coverage.length} 个来源里有 {working} 个这一天工作正常。</p>}
  </article>
}

function Item({ item, number }: { item: DigestItem; number: number }) {
  const { note } = item
  const Doubt = certainties[note?.certainty || 'claimed'].icon
  const reports = representativeReports(item)
  const heading = <><span className="item-number">{number}</span>{item.title}</>
  return <li id={`item-${number}`} className="digest-item">
    <h3>{item.event_key ? <Link href={hrefTo('news', item.event_key)}>{heading}</Link> : heading}</h3>
    {note?.original && note.original !== item.title && <small className="item-original">{note.original}</small>}
    {note?.news && <p className="item-news"><strong>新进展</strong>{note.news}{note.told && <small>上次告诉你的是：{note.told}</small>}</p>}
    {(note?.reason || item.summary) && <p>{note?.reason || item.summary}</p>}
    {note && note.certainty !== 'confirmed' && <p className="event-certainty claimed"><Doubt size={16} />{certainties[note.certainty].text}</p>}
    {(item.handling === 'immediate' || reports.length > 0) && <div className="digest-links">{item.handling === 'immediate' && <span className="status-pill info">推送过</span>}
      {reports.map((report) => <a key={report.link} href={report.link} target="_blank" rel="noreferrer" title={report.title}>
        {report.publisher || (reports.length === 1 ? '查看原文' : tierLabels[report.tier])}{report.tier === 'primary' && report.publisher && <small>官方</small>}{report.relation && relationLabels[report.relation] && <small>{relationLabels[report.relation]}</small>}<ArrowUpRight size={14} /></a>)}</div>}
  </li>
}
