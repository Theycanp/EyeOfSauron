import { useState } from 'react'
import { Flame } from 'lucide-react'
import type { SocialSnapshot } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { navigate, useRoute } from '../../shared/router'
import { ResourceView } from '../../shared/ui/ResourceView'
import { SocialTopicList } from './SocialTopicList'

const windows = [[24, '今天'], [72, '三天'], [168, '一周']] as const

export function SocialPage() {
  const { api } = useConsole()
  const asked = Number(useRoute().query.get('hours'))
  const hours = windows.find(([value]) => value === asked)?.[0] ?? 24
  const topics = useResource(`social:${hours}`, () => api.social(hours), { every: 300 })
  return <div className="social-page">
    <div className="segmented" role="group" aria-label="时间范围">{windows.map(([value, label]) => <button key={value} aria-pressed={hours === value} onClick={() => navigate(hrefTo('social', null, { hours: value === 24 ? null : value }), { replace: true })}>{label}</button>)}</div>
    <ResourceView resource={topics} waiting="正在读取社会热点…">{(snapshot) => <Topics snapshot={snapshot} />}</ResourceView>
  </div>
}

function Topics({ snapshot }: { snapshot: SocialSnapshot }) {
  const [category, setCategory] = useState('')
  const categories = [...new Set(snapshot.topics.map((topic) => topic.category))]
  // A category that the chosen window does not contain is no filter.
  const active = categories.includes(category) ? category : ''
  const shown = snapshot.topics.filter((topic) => !active || topic.category === active)
  const { accepted = 0, rejected = 0, merged = 0 } = snapshot.totals
  return <>
    {categories.length > 1 && <label className="social-filter"><span className="sr-only">类别</span><select aria-label="类别" value={active} onChange={(event) => setCategory(event.target.value)}><option value="">全部类别</option>{categories.map((item) => <option key={item}>{item}</option>)}</select></label>}
    {shown.length ? <SocialTopicList topics={shown} /> : <section className="empty-state"><div className="empty-icon"><Flame size={29} /></div><h3>这段时间没有收录社会热点</h3><p>热榜每十分钟读一次，新话题出现两次以上才会判断。</p></section>}
    <p className="quiet-note">这里看的是大家在关注什么，不是事情有多严重。这段时间看过 {accepted + rejected + merged} 个上榜话题，收录 {accepted} 个；其余是娱乐、体育、宣传或没有具体事件的话题。微博、X 和 Reddit 不允许免登录自动读取，没有接入。</p>
  </>
}
