import { useState } from 'react'
import { ChevronDown, Flame } from 'lucide-react'
import type { SocialSnapshot } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { navigate, useRoute } from '../../shared/router'
import { ResourceView } from '../../shared/ui/ResourceView'
import { SocialTopicList } from './SocialTopicList'

const windows = [[24, '今天'], [72, '三天'], [168, '一周']] as const

const places = [['all', '全部'], ['home', '国内'], ['abroad', '国外']] as const
type Place = (typeof places)[number][0]
const AT_ONCE = 30

export function SocialPage() {
  const { api } = useConsole()
  const { query } = useRoute()
  const hours = windows.find(([value]) => value === Number(query.get('hours')))?.[0] ?? 24
  const place = places.find(([value]) => value === query.get('place'))?.[0] ?? 'all'
  const topics = useResource(`social:${hours}`, () => api.social(hours), { every: 300 })
  const go = (next: { hours?: number; place?: Place }) => {
    const asked = { hours, place, ...next }
    navigate(hrefTo('social', null, { hours: asked.hours === 24 ? null : asked.hours, place: asked.place === 'all' ? null : asked.place }), { replace: true })
  }
  return <div className="social-page">
    <div className="social-tools">
      <div className="segmented" role="group" aria-label="时间范围">{windows.map(([value, label]) => <button key={value} aria-pressed={hours === value} onClick={() => go({ hours: value })}>{label}</button>)}</div>
      <div className="segmented" role="group" aria-label="国内还是国外">{places.map(([value, label]) => <button key={value} aria-pressed={place === value} onClick={() => go({ place: value })}>{label}</button>)}</div>
    </div>
    <ResourceView resource={topics} waiting="正在读取社会热点…">{(snapshot) => <Topics key={`${hours} ${place}`} snapshot={snapshot} place={place} />}</ResourceView>
  </div>
}

function Topics({ snapshot, place }: { snapshot: SocialSnapshot; place: Place }) {
  const [category, setCategory] = useState('')
  const [length, setLength] = useState(AT_ONCE)
  const here = snapshot.topics.filter((topic) => place === 'all' || (topic.region === 'CN') === (place === 'home'))
  const categories = [...new Set(here.map((topic) => topic.category))]
  // A category that the chosen window does not contain is no filter.
  const active = categories.includes(category) ? category : ''
  const found = here.filter((topic) => !active || topic.category === active)
  const left = found.length - length
  const { accepted = 0, rejected = 0, merged = 0 } = snapshot.totals
  return <>
    {found.length > 0 && <div className="social-count"><p>共 {found.length} 条，重要的在前</p>
      {categories.length > 1 && <label><span className="sr-only">类别</span><select aria-label="类别" value={active} onChange={(event) => { setCategory(event.target.value); setLength(AT_ONCE) }}><option value="">全部类别</option>{categories.map((item) => <option key={item}>{item}</option>)}</select></label>}</div>}
    {found.length ? <SocialTopicList topics={found.slice(0, length)} /> : <section className="empty-state"><div className="empty-icon"><Flame size={29} /></div><h3>这段时间没有收录社会热点</h3><p>热榜每十分钟读一次，新话题出现两次以上才会判断。</p></section>}
    {left > 0 && <button className="button subtle social-more" onClick={() => setLength(length + AT_ONCE)}><ChevronDown size={16} />再看 {Math.min(left, AT_ONCE)} 条</button>}
    <p className="quiet-note">这里看的是大家在关注什么，不是事情有多严重。这段时间看过 {accepted + rejected + merged} 个上榜话题，收录 {accepted} 个；其余是娱乐、体育、宣传或没有具体事件的话题。微博、X 和 Reddit 不允许免登录自动读取，没有接入。</p>
  </>
}
