import { useEffect, useRef, useState } from 'react'
import { CircleCheck, FlaskConical, PauseCircle, PlayCircle, RefreshCw, RotateCcw } from 'lucide-react'
import type { AiErrorKind, AiModel, AiSettings, AiSnapshot, AiTask, AiTrial } from '../../shared/types'
import { useAction, useConsole, useDraft } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { shortTime } from '../../shared/time'
import { ActionNote } from '../../shared/ui/ActionNote'
import { DraftActions } from '../../shared/ui/DraftActions'
import { DigestText } from '../../shared/ui/DigestText'
import { ResourceView } from '../../shared/ui/ResourceView'
import './ai.css'

const errorLabels: Record<AiErrorKind, string> = {
  quota: '额度用完', auth: '密钥被拒绝', rate: '请求过快', missing: '模型不可用', network: '网络不通', server: '接口出错', output: '答案格式不对',
}
const purposeLabels: Record<AiSnapshot['usage'][number]['purpose'], string> = {
  triage: '标题初筛', push: '推送复核', digest: '日报选题复核', link: '同一事件判断', social: '社会热点筛选', summary: '日报综述', trial: '模型试用',
}
type Switch = 'triage_headlines' | 'review_pushes' | 'review_digest' | 'link_events' | 'sort_hot_topics'
const tasks: Array<{ id: AiTask; label: string; hint: string; switches: Array<[Switch, string]> }> = [
  { id: 'triage', label: '标题初筛', hint: '每条新标题先由便宜的模型粗看一遍，免得规则漏掉重要的事。', switches: [['triage_headlines', '启用初筛']] },
  { id: 'review', label: '重要性复核', hint: '选出候选后，由 AI 判断有多重要、值不值得打断你，并写中文标题和理由。', switches: [['review_pushes', '推送前复核'], ['review_digest', '日报选题前复核']] },
  { id: 'link', label: '同一事件判断', hint: '把不同媒体对同一件事的报道归到一起，减少重复，也让“多家媒体证实”更准。', switches: [['link_events', '启用归并']] },
  { id: 'social', label: '社会热点筛选', hint: '从各平台热榜里挑出有代表性的社会事件，去掉明星、体育、游戏和宣传。', switches: [['sort_hot_topics', '启用筛选']] },
  { id: 'digest', label: '日报综述', hint: '每晚写日报开头的综合摘要。是否生成由日报设置决定。', switches: [] },
]
const slots = ['首选', '备用 1', '备用 2', '备用 3', '备用 4']

function trialText(trial: AiTrial): string {
  if (trial.error_kind) return `试用失败：${errorLabels[trial.error_kind]}`
  const parts = [`复核 ${trial.review_right ?? 0}/${trial.review_total ?? 0}`, `归并 ${trial.link_right ?? 0}/${trial.link_total ?? 0}`, `${(trial.duration_ms / 1000).toFixed(1)} 秒`]
  if (trial.cost_usd !== undefined) parts.push(`$${trial.cost_usd.toFixed(4)}`)
  return parts.join(' · ')
}

export function AiPage() {
  const { api } = useConsole()
  const resource = useResource('ai', () => api.ai(), { every: 60 })
  return <ResourceView resource={resource} waiting="正在读取 AI 设置…">{(snapshot) => <AiContent snapshot={snapshot} reload={resource.reload} change={resource.change} />}</ResourceView>
}

function AiContent({ snapshot, reload, change }: { snapshot: AiSnapshot; reload: () => Promise<boolean>; change: (update: (data: AiSnapshot) => AiSnapshot) => void }) {
  const { api, can } = useConsole()
  const canWrite = can('settings:write')
  const saved = useDraft<AiSettings>(snapshot.settings, snapshot.revision)
  const draft = saved.value || snapshot.settings
  const action = useAction()
  const saving = useAction()
  const [showAll, setShowAll] = useState(false)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])

  const act = (name: string, work: () => Promise<string>) => action.run(async () => { const text = await work(); await reload(); return text }, name)
  const finish = async (id: string): Promise<Record<string, unknown>> => {
    for (let attempt = 0; attempt < 150 && alive.current; attempt += 1) {
      const { job } = await api.aiJob(id)
      if (job.status === 'succeeded') return job.result || {}
      if (job.status === 'failed' || job.status === 'cancelled') throw new Error(job.error || '任务没有完成')
      await new Promise((resolve) => window.setTimeout(resolve, 1500))
    }
    throw new Error('等待超时，请稍后刷新查看结果')
  }
  const refresh = () => act('refresh', async () => {
    const result = await finish((await api.refreshAiModels()).job.id)
    const added = Array.isArray(result.added) ? result.added : []
    return added.length ? `发现 ${added.length} 个新模型：${added.join('、')}` : '模型清单已是最新'
  })
  const tryModel = (model: string) => act(`trial:${model}`, async () => {
    const trial = await finish((await api.tryAiModel(model)).job.id) as unknown as AiTrial
    return `${model}：${trialText(trial)}`
  })
  const resume = () => act('resume', async () => { await api.resumeAi(); return '已取消暂停，下一个事件会重新尝试' })
  const save = () => saving.run(async () => {
    const result = await api.saveAi(draft, saved.revision)
    change((current) => ({ ...current, settings: draft, revision: result.revision }))
    saved.reset()
    return 'AI 设置已保存，几秒内生效'
  })

  const textModels = snapshot.models.filter((item) => item.kind === 'text')
  const working = action.busy
  const disabled = !canWrite || saving.busy !== null
  const now = snapshot.server_time
  const byId = new Map(snapshot.models.map((item) => [item.model_id, item]))
  const resting = snapshot.gateway.blocked_until > now
  // Use is counted by UTC day, which changes at 08:00 in Beijing.
  const countedDay = new Date(now * 1000).toISOString().slice(0, 10)
  const use = snapshot.usage.filter((item) => item.budget_day === countedDay)
  const calls = use.reduce((sum, item) => sum + item.calls, 0)
  const failed = use.reduce((sum, item) => sum + item.failed, 0)
  const since = shortTime(Math.floor(now / 86400) * 86400, now * 1000)

  const chainOf = (task: AiTask) => draft.models[task]?.length ? draft.models[task] : snapshot.tasks[task].default
  const setChain = (task: AiTask, index: number, value: string) => {
    const chain = [...chainOf(task)]
    if (value) chain[index] = value
    else chain.splice(index, 1)
    const unique = chain.filter((item, position) => Boolean(item) && chain.indexOf(item) === position)
    saved.edit({ ...draft, models: { ...draft.models, [task]: unique } })
  }
  const resetChain = (task: AiTask) => {
    const models = { ...draft.models }
    delete models[task]
    saved.edit({ ...draft, models })
  }
  const state = (item: AiModel | undefined): { tone: string; text: string } => {
    if (!item) return { tone: 'unknown', text: '清单里没有' }
    if (!item.available) return { tone: 'warning', text: '已下架' }
    if (item.blocked_until > now) return { tone: 'warning', text: `${item.error_kind ? errorLabels[item.error_kind] : '暂停'}，${shortTime(item.blocked_until)} 再试` }
    if (item.last_ok_at) return { tone: 'ok', text: '正常' }
    return { tone: 'unknown', text: '还没用过' }
  }
  const concrete = (value: string) => value.startsWith('latest:') ? snapshot.families.find((item) => item.value === value)?.current || '' : value
  const visible = showAll ? snapshot.models : textModels.filter((item) => item.available)

  return <div className="page-stack ai-page">
    <ActionNote action={action} />

    <section className={`ai-status ${resting ? 'resting' : ''}`} aria-label="接口状态">
      {resting ? <PauseCircle size={22} /> : <CircleCheck size={22} />}
      <div><strong>{resting ? `AI 暂停中：${snapshot.gateway.kind ? errorLabels[snapshot.gateway.kind] : '接口没有响应'}` : 'AI 接口正常'}</strong>
        <p>{resting ? `现在由规则判断，新闻不会漏收。${shortTime(snapshot.gateway.blocked_until)} 自动再试，恢复后会补看这段时间的新闻。` : snapshot.gateway.last_ok_at ? `最近一次成功：${shortTime(snapshot.gateway.last_ok_at)}` : '还没有调用记录'}</p>
        <p>从 {since} 起调用 {calls} 次{failed > 0 ? `，失败 ${failed} 次` : ''}；近 7 天把 {snapshot.links.same} 对报道判为同一件事{snapshot.waiting_review > 0 ? `；${snapshot.waiting_review} 个事件等待补看` : ''}。</p></div>
      {resting && <button className="button subtle" disabled={!canWrite || working !== null} onClick={() => { void resume() }}><PlayCircle size={16} />立即再试</button>}
    </section>

    <section className="panel"><div className="panel-header"><div><h2>每项工作用哪个模型</h2><p>按顺序尝试：首选失败、限流或额度用完时，自动换下一个；全部不可用时退回规则。选“系列最新版”会在模型更新后自动跟上。</p></div></div>
      <div className="ai-tasks">{tasks.filter((task) => task.id in snapshot.tasks).map((task) => { const chain = chainOf(task.id); return <fieldset key={task.id} className="ai-task" disabled={disabled}>
        <legend>{task.label}</legend><p>{task.hint}</p>
        {task.switches.length > 0 && <div className="ai-switches">{task.switches.map(([name, label]) => <label key={name}><input type="checkbox" checked={draft[name] !== false} onChange={(event) => saved.edit({ ...draft, [name]: event.target.checked })} /><span>{label}</span></label>)}</div>}
        <div className="ai-chain">{slots.map((slot, index) => {
          const value = chain[index] || ''
          if (index > chain.length || index >= Math.max(3, chain.length)) return null
          const health = value ? state(byId.get(concrete(value))) : null
          return <label key={slot}><span>{slot}</span>
            <select aria-label={`${task.label}：${slot}`} value={value} onChange={(event) => setChain(task.id, index, event.target.value)}>
              {(index > 0 || !value) && <option value="">不使用</option>}
              {value.startsWith('latest:') && !snapshot.families.some((family) => family.value === value) && <option value={value}>{value.slice(7)} 最新版（接口已没有这个系列，暂用默认搭配）</option>}
              {snapshot.families.length > 0 && <optgroup label="系列最新版（自动跟随）">{snapshot.families.map((family) => <option key={family.value} value={family.value}>{family.family} 最新版{family.current ? `（现为 ${family.current}）` : ''}</option>)}</optgroup>}
              <optgroup label="指定模型">{textModels.filter((item) => item.available || item.model_id === value).map((item) => <option key={item.model_id} value={item.model_id}>{item.model_id}{item.available ? '' : '（已下架）'}</option>)}
                {value && !value.startsWith('latest:') && !byId.has(value) && <option value={value}>{value}（清单里没有）</option>}</optgroup>
            </select>
            {health && <small className="ai-health"><span className={`health-dot ${health.tone}`} />{health.text}</small>}</label> })}</div>
        {draft.models[task.id]?.length ? <button type="button" className="button subtle ai-reset" onClick={() => resetChain(task.id)}><RotateCcw size={15} />恢复默认</button> : <small>正在使用默认搭配</small>}
      </fieldset> })}</div>
      <div className="ai-limit"><label><span>每日调用保护线</span><input type="number" min={0} max={20000} step={100} aria-label="每日调用保护线" value={draft.daily_calls} disabled={disabled} onChange={(event) => saved.edit({ ...draft, daily_calls: Number(event.target.value) })} /></label><small>防止异常时无限调用，不是日常预算。平时每天几百次。</small></div>
      <DraftActions draft={saved} action={saving} label="保存 AI 设置" locked={!canWrite} onSave={() => { void save() }} />
    </section>

    <section className="panel"><div className="panel-header"><div><h2>接口提供的模型</h2><p>{snapshot.catalogue_at ? `清单更新于 ${shortTime(snapshot.catalogue_at)}，每 6 小时自动更新。` : '还没有取得模型清单。'}“试用”会用一组固定的虚构考题测准确、速度和花费，再写一篇日报综述给你看。</p></div>
      <button className="button subtle" disabled={!canWrite || working !== null} onClick={() => { void refresh() }}><RefreshCw className={working === 'refresh' ? 'spin' : ''} size={16} />更新清单</button></div>
      <ul className="ai-models">{visible.map((item) => { const health = state(item); return <li key={item.model_id}>
        <div><strong>{item.model_id}</strong>{now - item.first_seen_at < 14 * 86400 && item.first_seen_at > Math.min(...snapshot.models.map((model) => model.first_seen_at)) && <span className="ai-new">新</span>}
          <small><span className={`health-dot ${health.tone}`} />{item.kind === 'text' ? health.text : `不能用于判断新闻（${item.kind === 'image' ? '图像' : item.kind === 'audio' ? '音频' : '专用'}模型）`}</small></div>
        <small className="ai-trial">{item.trial ? <>{trialText(item.trial)}<br />{shortTime(item.trial.tested_at)}</> : item.kind === 'text' ? '没有试用过' : ''}</small>
        {item.trial?.digest_sample && <details className="ai-sample"><summary>看它写的日报综述</summary><DigestText text={item.trial.digest_sample} /></details>}
        {item.kind === 'text' && item.available && <button className="button subtle" aria-label={`试用 ${item.model_id}`} disabled={!canWrite || working !== null} onClick={() => { void tryModel(item.model_id) }}><FlaskConical className={working === `trial:${item.model_id}` ? 'spin' : ''} size={15} />{working === `trial:${item.model_id}` ? '试用中' : '试用'}</button>}
      </li> })}</ul>
      <button className="button subtle ai-more" onClick={() => setShowAll(!showAll)}>{showAll ? '只看可用的文本模型' : `显示全部 ${snapshot.models.length} 个`}</button>
    </section>

    {snapshot.usage.length > 0 && <section className="panel"><div className="panel-header"><div><h2>近 30 天用量</h2><p>只算 EyeOfSauron 自己的调用，费用以接口账单为准。</p></div></div>
      <div className="table-wrap"><table className="wide-table"><thead><tr><th>日期（世界时）</th><th>用途</th><th>模型</th><th>调用</th><th>平均用时</th><th>输入 / 输出词元</th></tr></thead>
        <tbody>{snapshot.usage.slice(0, 40).map((item) => <tr key={`${item.budget_day}-${item.purpose}-${item.model}`}><td>{item.budget_day}</td><td>{purposeLabels[item.purpose]}</td><td>{item.model || '—'}</td><td>{item.calls}{item.failed > 0 && <small> 失败 {item.failed}</small>}</td><td>{item.average_ms ? `${(item.average_ms / 1000).toFixed(1)} 秒` : '—'}</td><td>{item.input_tokens} / {item.output_tokens}</td></tr>)}</tbody></table></div></section>}
  </div>
}
