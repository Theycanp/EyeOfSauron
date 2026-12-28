import { BellRing, ChevronRight, ShieldCheck } from 'lucide-react'
import type { AttentionDecision, StatusResponse, Verdict } from '../../shared/types'
import { useAction, useConsole, useDraft } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { DraftActions } from '../../shared/ui/DraftActions'
import { Link } from '../../shared/ui/Link'
import { ResourceView } from '../../shared/ui/ResourceView'
import { VerdictButtons } from '../../shared/ui/VerdictButtons'
import { shortTime } from '../../shared/time'
import './attention.css'

const outcomeLabels: Record<AttentionDecision['outcome'], string> = { push: '已推送', hold: '未打断', suppress: '同话题已推送' }
type NumberField = 'push_score' | 'corroborated_score' | 'corroborated_publishers' | 'urgent_score' | 'max_age_minutes' | 'daily_limit' | 'story_cooldown_hours'
const numberFields: Array<[NumberField, string, string, number, number]> = [
  ['push_score', '推送线', '单家媒体报道时需要达到的分数', 30, 100],
  ['corroborated_score', '多源推送线', '达到指定媒体数量后可以放宽到的分数', 30, 100],
  ['corroborated_publishers', '多源媒体数', '几家独立媒体报道才算多源确认', 2, 10],
  ['urgent_score', '最高优先级线', '达到后用最高优先级推送', 40, 100],
  ['max_age_minutes', '新近时限（分钟）', '报道超过这个时间就不再打断', 10, 2880],
  ['daily_limit', '每日上限（条）', '过半后门槛自动提高，只有特别重大的事能超出', 0, 50],
  ['story_cooldown_hours', '同话题冷却（小时）', '同一话题推过之后，要明显更重大才会再推', 0, 168],
]

function decisionTime(item: AttentionDecision): number { return item.last_push_at || item.decided_at }

export function AttentionPage() {
  const { api, can } = useConsole()
  const snapshot = useResource('attention', () => api.attention(), { every: 60 })
  const status = useResource<StatusResponse>('status', () => api.status())
  const draft = useDraft(snapshot.data?.settings ?? null, snapshot.data?.revision ?? 0)
  const action = useAction()
  const save = () => action.run(async () => {
    const { value, revision } = draft
    if (!value) return
    const saved = await api.saveAttention(value, revision)
    snapshot.change((current) => ({ ...current, settings: value, revision: saved.revision }))
    draft.reset()
    return '推送策略已保存，几秒内生效'
  })
  const judged = (key: string, verdict: Verdict | null) => snapshot.change((current) => ({ ...current, decisions: current.decisions.map((item) => item.event_key === key ? { ...item, verdict } : item) }))

  return <div className="page-stack attention-page"><ResourceView resource={snapshot} waiting="正在读取推送决策…">{(data) => {
    // An older push that was judged again belongs to neither list.
    const since = (snapshot.at ?? 0) / 1000 - data.window_hours * 3600
    const pushes = data.decisions.filter((item) => item.last_push_at && item.last_push_at >= since)
    const nearMisses = data.decisions.filter((item) => !item.last_push_at)
    const quiet = status.data?.quiet_hours
    const settings = draft.value || data.settings
    const disabled = !can('settings:write') || action.busy !== null
    return <>
      <p className="quiet-note">每件事都按影响、是否已经发生、几家媒体证实、有没有告诉过你来决定推不推。过去 {data.window_hours} 小时推送 {pushes.length} 件，另有 {(data.totals.hold || 0) + (data.totals.suppress || 0)} 件判断后没有打断你。</p>
      {data.unassessed > 0 && <p className="quiet-note">还有 {data.unassessed} 篇旧报道在重新评估，期间旧事件的分数可能变化。</p>}

      <section className="panel" aria-label="已推送"><div className="panel-header"><div><h2><BellRing size={17} />已推送</h2><p>推得对不对，点一下告诉系统。</p></div></div>
        {pushes.length ? <DecisionList items={pushes} onJudged={judged} /> : <div className="empty-compact">这段时间没有够得上推送的事。</div>}</section>
      <section className="panel" aria-label="差一点就推送"><div className="panel-header"><div><h2><ShieldCheck size={17} />差一点就推送</h2><p>分数从高到低。其中有该推的，请点“该推”。</p></div></div>
        {nearMisses.length ? <DecisionList items={nearMisses.slice(0, 20)} onJudged={judged} /> : <div className="empty-compact">还没有记录。</div>}</section>

      <section className="panel"><div className="panel-header"><div><h2>推送策略</h2><p>分数范围 0–100。保存后几秒内生效。</p></div></div>
        <div className="attention-settings">
          <label className="attention-switch"><input type="checkbox" checked={settings.enabled} disabled={disabled} onChange={(event) => draft.edit({ ...settings, enabled: event.target.checked })} /><span>由重要性判断决定推送</span></label>
          {!settings.enabled && <p className="quiet-note">关掉后会退回只看标题的旧规则，误报会明显增多。</p>}
          <div className="attention-grid">{numberFields.map(([name, label, hint, min, max]) => <label key={name}><span>{label}</span>
            <input type="number" min={min} max={max} step="1" aria-label={label} value={settings[name]} disabled={disabled} onChange={(event) => draft.edit({ ...settings, [name]: Number(event.target.value) })} /><small>{hint}</small></label>)}</div>
          <label className="attention-switch"><input type="checkbox" checked={settings.market_brief} disabled={disabled} onChange={(event) => draft.edit({ ...settings, market_brief: event.target.checked })} /><span>早上 8 点发一条市场早报（不响铃）：隔夜美股、夜里没推送的财经大事、当天要看的数据</span></label>
          <Link className="setting-link" href={hrefTo('weather')}><span>夜间静音{status.data ? quiet ? `：${quiet[0]} 到 ${quiet[1]}` : '：关' : ''}<small>{quiet ? '新闻和天气共用' : '夜里的消息马上响'}，在“天气”页最下面的设置里改</small></span><ChevronRight size={17} /></Link>
          <Link className="setting-link" href={hrefTo('ai')}><span>AI 复核用哪个模型<small>在“AI 模型”页里选</small></span><ChevronRight size={17} /></Link>
        </div>
        <DraftActions draft={draft} action={action} label="保存推送策略" locked={!can('settings:write')} onSave={() => { void save() }} />
      </section>
    </>
  }}</ResourceView></div>
}

function verdictOf(item: AttentionDecision): Verdict | null {
  return item.verdict === 'push' || item.verdict === 'should_push' ? 'push' : item.verdict === 'no_push' || item.verdict === 'should_not_push' ? 'no_push' : null
}

function DecisionList({ items, onJudged }: { items: AttentionDecision[]; onJudged: (key: string, verdict: Verdict | null) => void }) {
  return <ul className="attention-list">{items.map((item) => <li key={item.event_key}>
    <span className={`attention-score ${item.last_push_at ? 'pushed' : ''}`} title="重要性分数">{Math.round(item.last_push_at && item.push_score ? item.push_score : item.score)}</span>
    <div className="attention-copy"><Link href={hrefTo('news', item.event_key)}>{item.headline_zh || item.headline}</Link>
      {item.reason_zh && <p>{item.reason_zh}</p>}
      <small>{outcomeLabels[item.last_push_at ? 'push' : item.outcome]} · {shortTime(decisionTime(item))} · {item.publishers} 家媒体 · {item.reasons.join('、')}</small>
      <VerdictButtons eventKey={item.event_key} headline={item.headline_zh || item.headline} verdict={verdictOf(item)} onChange={(verdict) => onJudged(item.event_key, verdict)} /></div>
  </li>)}</ul>
}
