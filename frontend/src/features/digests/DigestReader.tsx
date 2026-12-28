import type { ReactNode } from 'react'
import { ArrowUpRight, ShieldCheck } from 'lucide-react'
import type { DigestDetail, DigestItem } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { dateHeading, shortTime } from '../../shared/time'
import { Link } from '../../shared/ui/Link'
import { ResourceView } from '../../shared/ui/ResourceView'
import { SocialTopicList } from '../social/SocialTopicList'
import { citedSummary, representativeReports, type ReportView } from './digestModel'

const tierLabels: Record<ReportView['tier'], string> = { primary: '官方', secondary: '媒体', social: '社交平台' }
const relationLabels: Record<string, string> = { corroborates: '同样报道', contradicts: '说法不同', updates: '后续', context: '背景' }

export function DigestPage({ digestKey }: { digestKey: string }) {
  const { api } = useConsole()
  const digest = useResource(`digest:${digestKey}`, async () => (await api.digest(digestKey)).digest, { fresh: 300 })
  return <ResourceView resource={digest} waiting="正在读取日报…">{(data) => <Reader digest={data} />}</ResourceView>
}

function Reader({ digest }: { digest: DigestDetail }) {
  const items = digest.items || []
  const coverage = digest.coverage || []
  // Numbers stay those of the whole digest: the summary cites them.
  const numbered = items.map((item, index) => ({ item, number: index + 1 }))
  const sections = [
    { id: 'news', label: '要闻', items: numbered.filter(({ item }) => item.section !== 'technology') },
    { id: 'technology', label: '科技', items: numbered.filter(({ item }) => item.section === 'technology') },
  ].filter((section) => section.items.length > 0)
  const working = coverage.filter((item) => ['covered', 'quiet', 'ok', 'healthy'].includes(item.status)).length
  const date = /\d{4}-\d{2}-\d{2}/.exec(digest.digest_key)?.[0]
  return <article className="reader digest-reader" aria-label="日报内容">
    <h2 className="reader-title">{date ? dateHeading(date) : digest.title}</h2>
    <p className="reader-when">{shortTime(digest.period_end)} 截止，{digest.item_count} 条重点，{digest.source_count} 个来源</p>
    {digest.summary && <Summary text={digest.summary} items={items.length} />}
    {sections.map((section) => <section className="digest-section" key={section.id} aria-label={section.label}><h2>{section.label}<small>{section.items.length} 条</small></h2>
      <ol className="digest-items">{section.items.map(({ item, number }) => <Item key={item.event_key || item.cluster_key} item={item} number={number} />)}</ol></section>)}
    {(digest.social?.length || 0) > 0 && <section className="digest-section" aria-label="社会热点"><h2>社会热点<small>大家在关注的，不代表最重要</small></h2><SocialTopicList topics={digest.social || []} /></section>}
    {coverage.length > 0 && <p className="quiet-note"><ShieldCheck size={15} />{coverage.length} 个来源里有 {working} 个这一天工作正常。</p>}
  </article>
}

function Summary({ text, items }: { text: string; items: number }) {
  return <div className="digest-summary">{text.split(/\n{2,}/).map((paragraph) => {
    // The summary names the subject of each paragraph in 【】.
    const [lead = '', subject] = /^\s*【([^】]{1,40})】\s*/.exec(paragraph) || []
    return <div key={paragraph.slice(0, 40)}>{subject && <h2>{subject}</h2>}<p>{citedSummary(paragraph.slice(lead.length), items).map((part, index): ReactNode => 'cites' in part
      ? <Link className="citation" key={index} href={`#item-${part.cites}`} aria-label={`看第 ${part.cites} 条`}>{part.cites}</Link> : part.text)}</p></div>
  })}</div>
}

function Item({ item, number }: { item: DigestItem; number: number }) {
  const reports = representativeReports(item)
  const heading = <><span className="item-number">{number}</span>{item.title}</>
  return <li id={`item-${number}`} className="digest-item">
    <h3>{item.event_key ? <Link href={hrefTo('news', item.event_key)}>{heading}</Link> : heading}</h3>
    {item.summary && <p>{item.summary}</p>}
    {(item.handling === 'immediate' || reports.length > 0) && <div className="digest-links">{item.handling === 'immediate' && <span className="status-pill info">推送过</span>}
      {reports.map((report) => <a key={report.link} href={report.link} target="_blank" rel="noreferrer" title={report.title}>
        {report.publisher || (reports.length === 1 ? '查看原文' : tierLabels[report.tier])}{report.tier === 'primary' && report.publisher && <small>官方</small>}{report.relation && relationLabels[report.relation] && <small>{relationLabels[report.relation]}</small>}<ArrowUpRight size={14} /></a>)}</div>}
  </li>
}
