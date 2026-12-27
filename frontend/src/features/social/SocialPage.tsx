import { useCallback, useEffect, useMemo, useState } from 'react'
import { CircleAlert, Flame, RefreshCw } from 'lucide-react'
import { AdminApi, ApiError } from '../../shared/api'
import type { SocialSnapshot } from '../../shared/types'
import { SocialTopicList } from './SocialTopicList'

const windows = [[24, '今天'], [72, '三天'], [168, '一周']] as const

export function SocialPage({ api, onUnauthorized }: { api: AdminApi; onUnauthorized: () => void }) {
  const [hours, setHours] = useState<number>(24)
  const [category, setCategory] = useState('')
  const [snapshot, setSnapshot] = useState<SocialSnapshot | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try { setSnapshot(await api.social(hours)); setError('') }
    catch (cause) {
      if (cause instanceof ApiError && cause.status === 401) onUnauthorized()
      else setError(cause instanceof Error ? cause.message : '无法读取社会热点')
    } finally { setLoading(false) }
  }, [api, hours, onUnauthorized])

  useEffect(() => {
    const first = window.setTimeout(() => { void load() }, 0)
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void load() }, 120_000)
    return () => { window.clearTimeout(first); window.clearInterval(timer) }
  }, [load])

  const categories = useMemo(() => [...new Set((snapshot?.topics || []).map((topic) => topic.category))], [snapshot])
  // A category that the chosen window does not contain is no filter.
  const active = categories.includes(category) ? category : ''
  const topics = (snapshot?.topics || []).filter((topic) => !active || topic.category === active)
  const read = snapshot ? (snapshot.totals.accepted || 0) + (snapshot.totals.rejected || 0) + (snapshot.totals.merged || 0) : 0

  return <div className="page-stack social-page">
    <div className="attention-intro"><p>从百度、头条、知乎、抖音、贴吧、澎湃、腾讯新闻和国外的 Bluesky、纽约时报、谷歌趋势热榜里，挑出有代表性的社会事件。这里看的是公众关注，不是事情有多严重。</p>
      <button className="icon-button" aria-label="刷新社会热点" title="刷新" disabled={loading} onClick={() => { void load() }}><RefreshCw className={loading ? 'spin' : ''} size={18} /></button></div>
    <div className="filter-row"><div className="segmented" role="group" aria-label="时间范围">{windows.map(([value, label]) => <button key={value} aria-pressed={hours === value} className={hours === value ? 'active' : ''} onClick={() => setHours(value)}>{label}</button>)}</div>
      <label className="social-filter"><span className="sr-only">类别</span><select aria-label="类别" value={active} onChange={(event) => setCategory(event.target.value)}><option value="">全部类别</option>{categories.map((item) => <option key={item}>{item}</option>)}</select></label></div>
    {error && <div className="inline-error" role="alert"><CircleAlert size={17} /><span>{error}</span></div>}
    {!snapshot ? !error && <div className="loading-state"><RefreshCw className="spin" size={24} />正在读取社会热点…</div> : <>
      {topics.length ? <SocialTopicList topics={topics} /> : <section className="empty-state"><div className="empty-icon"><Flame size={29} /></div><h3>这段时间没有收录社会热点</h3><p>热榜每十分钟读一次，新话题出现两次以上才会判断。</p></section>}
      <p className="attention-note">这段时间看过 {read} 个上榜话题，收录 {snapshot.totals.accepted || 0} 个，其余是娱乐、体育、宣传或没有具体事件的话题。微博、X 和 Reddit 不允许免登录自动读取，没有接入。</p>
    </>}
  </div>
}
