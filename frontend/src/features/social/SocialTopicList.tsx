import { ExternalLink } from 'lucide-react'
import type { SocialTopic } from '../../shared/types'
import { formatDate } from '../../shared/utils'
import './social.css'

const valueLabels = ['', '无意义', '猎奇', '有意义', '反映一类问题', '触动普遍处境']

type Row = SocialTopic & { original?: string; detail?: string; last_seen_at?: number; reviewed?: boolean }

export function SocialTopicList({ topics }: { topics: Row[] }) {
  const groups = [
    { id: 'CN', label: '国内', items: topics.filter((topic) => topic.region === 'CN') },
    { id: 'INTL', label: '国外', items: topics.filter((topic) => topic.region !== 'CN') },
  ]
  return <div className="social-groups">{groups.map((group) => group.items.length > 0 && <section key={group.id} aria-label={group.label}>
    <h4 className="social-group-title">{group.label}</h4>
    <ul className="social-list">{group.items.map((topic) => <li key={topic.topic_id}>
      <span className="social-heat" title="热度 0–100，看名次、上榜平台数和持续时间"><strong>{Math.round(topic.heat)}</strong><small>热度</small></span>
      <div className="social-copy">
        <div className="social-title"><strong>{topic.title}</strong><span className="status-pill neutral">{topic.category}</span>{topic.value >= 4 && <span className="status-pill info">{valueLabels[topic.value]}</span>}{topic.reviewed === false && <span className="status-pill warning">未经 AI 筛选</span>}</div>
        {topic.reason && <p>{topic.reason}</p>}
        {topic.detail && <details><summary>平台简介</summary><p>{topic.detail}</p></details>}
        <small>{topic.boards.map((board) => `${board.name} 第 ${board.rank}`).join(' · ')} · 首见 {formatDate(topic.first_seen_at)}</small>
      </div>
      {topic.url && <a className="icon-button" href={topic.url} target="_blank" rel="noreferrer" aria-label={`查看：${topic.title}`} title="在平台查看"><ExternalLink size={16} /></a>}
    </li>)}</ul></section>)}</div>
}
