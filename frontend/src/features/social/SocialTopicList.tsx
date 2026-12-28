import { ChevronRight, ExternalLink, Newspaper } from 'lucide-react'
import type { SocialSnapshot, SocialTopic } from '../../shared/types'
import { hrefTo } from '../../shared/routes'
import { shortTime } from '../../shared/time'
import { Link } from '../../shared/ui/Link'
import './social.css'

const valueLabels = ['', '无意义', '猎奇', '有意义', '反映一类问题', '触动普遍处境']

type Row = SocialTopic & Partial<Omit<SocialSnapshot['topics'][number], keyof SocialTopic>>

/** In the order they were given: home and abroad come mixed. */
export function SocialTopicList<T extends Row>({ topics, isNew }: { topics: T[]; isNew?: (topic: T) => boolean }) {
  return <ul className="social-list" aria-label="社会热点">{topics.map((topic) => <li key={topic.topic_id}>
    <span className="social-heat" title="热度 0–100，看名次、上榜平台数和持续时间"><strong>{Math.round(topic.heat)}</strong><small>热度</small></span>
    <div className="social-copy">
      <div className="social-title"><strong>{isNew?.(topic) && <i className="social-new"><span className="sr-only">新增：</span></i>}{topic.title}</strong>{topic.region !== 'CN' && <span className="status-pill abroad">国外</span>}<span className="status-pill neutral">{topic.category}</span>{topic.value >= 4 && <span className="status-pill info">{valueLabels[topic.value]}</span>}{topic.reviewed === false && <span className="status-pill warning">未经 AI 筛选</span>}</div>
      {topic.reason && <p>{topic.reason}</p>}
      <small>{topic.boards.map((board) => `${board.name} 第 ${board.rank}`).join(' · ')} · {shortTime(topic.first_seen_at)}上榜</small>
      {topic.news && <Link className="social-news" href={hrefTo('news', topic.news.event_key)}><Newspaper size={15} />看报道<small>{topic.news.publishers} 家媒体</small><ChevronRight size={15} /></Link>}
      {topic.detail && <details><summary>平台上怎么说</summary><p>{topic.detail}</p></details>}
    </div>
    {topic.url && <a className="icon-button" href={topic.url} target="_blank" rel="noreferrer" aria-label={`查看：${topic.title}`} title="在平台查看"><ExternalLink size={16} /></a>}
  </li>)}</ul>
}
