import { useCallback, useEffect, useRef, useState } from 'react'
import { BellRing, CircleAlert, Coins, GraduationCap, RefreshCw, Save, ShieldCheck, ThumbsDown, ThumbsUp } from 'lucide-react'
import { AdminApi, ApiError } from '../../shared/api'
import type { AttentionDecision, AttentionSettings, AttentionSnapshot, EventVerdict } from '../../shared/types'
import { formatDate } from '../../shared/utils'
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

export function AttentionPage({ api, canWrite, onUnauthorized }: { api: AdminApi; canWrite: boolean; onUnauthorized: () => void }) {
  const [snapshot, setSnapshot] = useState<AttentionSnapshot | null>(null)
  const [draft, setDraft] = useState<AttentionSettings | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [verdicts, setVerdicts] = useState<Record<string, EventVerdict>>({})
  const dirty = Boolean(snapshot && draft && JSON.stringify(snapshot.settings) !== JSON.stringify(draft))
  const dirtyRef = useRef(false)
  useEffect(() => { dirtyRef.current = dirty }, [dirty])

  const failure = useCallback((cause: unknown) => {
    if (cause instanceof ApiError && cause.status === 401) onUnauthorized()
    else setError(cause instanceof Error ? cause.message : '无法读取推送决策')
  }, [onUnauthorized])

  const load = useCallback(async (replace: boolean) => {
    try {
      const result = await api.attention()
      setSnapshot(result)
      setError('')
      if (replace || !dirtyRef.current) setDraft(result.settings)
    } catch (cause) { failure(cause) }
  }, [api, failure])

  useEffect(() => {
    const first = window.setTimeout(() => { void load(true) }, 0)
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void load(false) }, 30_000)
    return () => { window.clearTimeout(first); window.clearInterval(timer) }
  }, [load])

  const save = async () => {
    if (!draft || !snapshot) return
    setBusy(true); setError(''); setMessage('')
    try {
      await api.saveAttention(draft, snapshot.revision)
      setMessage('推送策略已保存，几秒内生效')
      await load(true)
    } catch (cause) { failure(cause) } finally { setBusy(false) }
  }
  const judge = async (key: string, verdict: EventVerdict) => {
    setError('')
    try {
      await api.eventFeedback(key, verdict)
      setVerdicts((current) => ({ ...current, [key]: verdict }))
    } catch (cause) { failure(cause) }
  }

  const disabled = !canWrite || busy
  const pushes = snapshot?.decisions.filter((item) => item.last_push_at) || []
  const nearMisses = snapshot?.decisions.filter((item) => !item.last_push_at) || []
  const usage = snapshot?.usage || []
  const calls = usage.reduce((sum, item) => sum + item.calls, 0)
  const today = new Date().toISOString().slice(0, 10)
  const callsToday = usage.filter((item) => item.budget_day === today).reduce((sum, item) => sum + item.calls, 0)

  return <div className="page-stack attention-page">
    <div className="attention-intro"><p>每个事件都按影响、事实是否落地、几家媒体确认、是否已经告诉过你来决定推不推。</p>
      <button className="icon-button" aria-label="刷新推送决策" title="刷新" disabled={busy} onClick={() => { void load(false) }}><RefreshCw size={18} /></button></div>
    {error && <div className="inline-error" role="alert"><CircleAlert size={17} /><span>{error}</span></div>}
    {message && <p role="status" className="attention-message">{message}</p>}
    {!snapshot || !draft ? !error && <div className="loading-state"><RefreshCw className="spin" size={24} />正在读取推送决策…</div> : <>
      <section className="attention-facts" aria-label="概况">
        <div><BellRing size={17} /><strong>{pushes.length}</strong><span>过去 {snapshot.window_hours} 小时推送</span></div>
        <div><ShieldCheck size={17} /><strong>{(snapshot.totals.hold || 0) + (snapshot.totals.suppress || 0)}</strong><span>个事件判断后没有打断</span></div>
        <div><Coins size={17} /><strong>{callsToday}</strong><span>次 AI 复核（今日，上限 {snapshot.settings.ai_daily_calls}）</span></div>
        <div><GraduationCap size={17} /><strong>{snapshot.learned ? snapshot.learned.examples : '—'}</strong><span>{snapshot.learned ? `篇报道训练了词汇模型，${formatDate(snapshot.learned.trained_at)}` : '词汇模型尚未训练'}</span></div>
      </section>
      {snapshot.unassessed > 0 && <p className="attention-message">还有 {snapshot.unassessed} 篇旧报道在后台重新评估，期间旧事件的分数可能变化。</p>}

      <section className="panel"><div className="panel-header"><div><h2><BellRing size={17} />已推送</h2><p>点按反馈可以告诉系统判断得对不对，用来校准后续版本。</p></div></div>
        {pushes.length ? <DecisionList items={pushes} verdicts={verdicts} onJudge={judge} positive="should_push" negative="should_not_push" /> : <div className="empty-compact">这段时间没有达到推送线的事件。</div>}</section>
      <section className="panel"><div className="panel-header"><div><h2><ShieldCheck size={17} />差一点就推送</h2><p>按分数从高到低排列。如果其中有该推的，请点“该推”。</p></div></div>
        {nearMisses.length ? <DecisionList items={nearMisses.slice(0, 20)} verdicts={verdicts} onJudge={judge} positive="should_push" negative="should_not_push" /> : <div className="empty-compact">暂无记录。</div>}</section>

      <section className="panel"><div className="panel-header"><div><h2>推送策略</h2><p>分数范围 0–100。保存后几秒内生效，不需要重启。</p></div></div>
        <div className="attention-settings">
          <label className="attention-switch"><input type="checkbox" checked={draft.enabled} disabled={disabled} onChange={(event) => setDraft({ ...draft, enabled: event.target.checked })} /><span>启用事件推送</span></label>
          {!draft.enabled && <p className="attention-note">停用后会退回旧的标题规则推送，误报会明显增多。</p>}
          <div className="attention-grid">{numberFields.map(([name, label, hint, min, max]) => <label key={name}><span>{label}</span>
            <input type="number" min={min} max={max} step="1" aria-label={label} value={draft[name]} disabled={disabled} onChange={(event) => setDraft({ ...draft, [name]: Number(event.target.value) })} /><small>{hint}</small></label>)}</div>
        </div></section>

      <section className="panel"><div className="panel-header"><div><h2>AI 复核</h2><p>规则先筛出候选，AI 只看这少数几条，给出中文标题、理由和是否值得打断。AI 出错或额度用完时退回规则判断。</p></div></div>
        <div className="attention-settings">
          <label className="attention-switch"><input type="checkbox" checked={draft.ai_push_enabled} disabled={disabled} onChange={(event) => setDraft({ ...draft, ai_push_enabled: event.target.checked })} /><span>推送前复核</span></label>
          <label className="attention-switch"><input type="checkbox" checked={draft.ai_digest_enabled} disabled={disabled} onChange={(event) => setDraft({ ...draft, ai_digest_enabled: event.target.checked })} /><span>日报选题前复核</span></label>
          <div className="attention-grid"><label><span>每日调用上限</span><input type="number" min={0} max={500} step="1" aria-label="每日调用上限" value={draft.ai_daily_calls} disabled={disabled} onChange={(event) => setDraft({ ...draft, ai_daily_calls: Number(event.target.value) })} /><small>按 UTC 日计算，达到后当天不再调用</small></label></div>
          {usage.length > 0 && <div className="quality-table-wrap"><table className="quality-table"><thead><tr><th>日期（UTC）</th><th>用途</th><th>模型</th><th>调用</th><th>事件</th><th>输入 / 输出词元</th></tr></thead>
            <tbody>{usage.slice(0, 14).map((item) => <tr key={`${item.budget_day}-${item.purpose}-${item.model}`}><td>{item.budget_day}</td><td>{item.purpose === 'push' ? '推送' : item.purpose === 'digest' ? '日报' : '试验'}</td><td>{item.model || '—'}</td><td>{item.calls}{item.failed > 0 && <small>失败 {item.failed}</small>}</td><td>{item.events}</td><td>{item.input_tokens} / {item.output_tokens}</td></tr>)}</tbody></table>
            <p className="attention-note">近 30 天共 {calls} 次。实际费用以接口服务商账单为准。</p></div>}
        </div></section>
      <div className="dialog-actions"><button className="button primary" disabled={disabled || !dirty} onClick={() => { void save() }}><Save size={16} />保存推送策略</button></div>
    </>}
  </div>
}

function DecisionList({ items, verdicts, onJudge, positive, negative }: {
  items: AttentionDecision[]; verdicts: Record<string, EventVerdict>; positive: EventVerdict; negative: EventVerdict
  onJudge: (key: string, verdict: EventVerdict) => Promise<void>
}) {
  return <ul className="attention-list">{items.map((item) => <li key={item.event_key}>
    <span className={`attention-score ${item.last_push_at ? 'pushed' : ''}`}>{Math.round(item.last_push_at && item.push_score ? item.push_score : item.score)}</span>
    <div className="attention-copy"><strong>{item.headline_zh || item.headline}</strong>
      {item.headline_zh && <small>{item.headline}</small>}
      {item.reason_zh && <p>{item.reason_zh}</p>}
      <small>{outcomeLabels[item.last_push_at ? 'push' : item.outcome]} · {formatDate(decisionTime(item))} · {item.publishers} 家媒体 · {item.reasons.join('、')}</small></div>
    <div className="row-actions">
      <button className="icon-button" title="该推" aria-label={`该推：${item.headline}`} aria-pressed={verdicts[item.event_key] === positive} onClick={() => { void onJudge(item.event_key, positive) }}><ThumbsUp size={16} /></button>
      <button className="icon-button" title="不该推" aria-label={`不该推：${item.headline}`} aria-pressed={verdicts[item.event_key] === negative} onClick={() => { void onJudge(item.event_key, negative) }}><ThumbsDown size={16} /></button>
    </div></li>)}</ul>
}
