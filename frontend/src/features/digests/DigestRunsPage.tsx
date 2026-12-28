import { useRef } from 'react'
import { FileText, RefreshCw } from 'lucide-react'
import { errorText } from '../../shared/api'
import type { DigestGenerationAttempt, DigestRun } from '../../shared/types'
import { useAction, useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { dateHeading, shortTime } from '../../shared/time'
import { ActionNote } from '../../shared/ui/ActionNote'
import { ResourceView } from '../../shared/ui/ResourceView'

const states: Record<DigestRun['state'], { label: string; tone: string }> = {
  ai_published: { label: '已发布', tone: 'positive' },
  generating: { label: '正在生成', tone: 'info' },
  retry_exhausted: { label: '不再重试', tone: 'warning' },
  ai_retrying: { label: '等待 AI 重试', tone: 'warning' },
  algorithm_published: { label: '已发布，没有 AI 综述', tone: 'neutral' },
  preparation_failed: { label: '准备失败', tone: 'negative' },
  unpublished: { label: '尚未发布', tone: 'neutral' },
}
const attemptLabels: Record<string, string> = {
  running: '进行中', succeeded: '成功', failed: '失败', interrupted: '已中断',
}

export function DigestRunsPage() {
  const { api, can } = useConsole()
  const canRetry = can('operations:write')
  const history = useResource('digest-runs', async () => (await api.digestRuns()).runs)
  const action = useAction()
  const inFlight = useRef(false)
  const requestIds = useRef(new Map<string, string>())
  const replace = (key: string, change: (run: DigestRun) => DigestRun) => history.change((runs) => runs.map((run) => run.digest_key === key ? change(run) : run))

  const retry = async (run: DigestRun) => {
    if (inFlight.current || !canRetry || !retryEligible(run)) return
    inFlight.current = true
    // The same identity is used again when the network result is uncertain, so a second press cannot schedule twice.
    const requestId = requestIds.current.get(run.digest_key) || crypto.randomUUID()
    requestIds.current.set(run.digest_key, requestId)
    await action.run(async () => {
      await api.retryDigestNow(run.digest_key, requestId)
      requestIds.current.delete(run.digest_key)
      replace(run.digest_key, (current) => ({ ...current, can_retry_now: false }))
      const accepted = `${run.digest_key} 已安排提前重试；次数和截止时间不变。`
      try {
        const { run: fresh } = await api.digestRun(run.digest_key)
        replace(run.digest_key, () => fresh)
      } catch (failure) { return `${accepted}最新进度没有读到（${errorText(failure)}）。` }
      return accepted
    }, run.digest_key)
    inFlight.current = false
  }

  return <section className="page-stack" aria-label="日报运行记录">
    <p className="quiet-note">最近 30 期。每期最多试 5 次，从第一次失败起 5 小时内有效；提前重试只是把下一次挪到现在。</p>
    <ActionNote action={action} />
    <ResourceView resource={history} waiting="正在读取运行记录…">{(runs) => runs.length ? <div className="digest-run-list">{runs.map((run) => {
        const state = states[run.state] || states.unpublished
        const errors = run.attempts.filter((attempt) => attempt.error)
        const latestError = errors[0]?.error || run.retry?.last_error
        const firstError = errors.at(-1)?.error
        return <article className="panel facts digest-run-card" key={run.digest_key} aria-label={`运行记录 ${run.digest_key}`}>
          <div className="panel-header"><div><h3>{dateHeading(run.digest_key.replace(/^daily:/, ''))}</h3><span className={`status-pill ${state.tone}`}>{state.label}</span></div></div>
          <dl>
            <div><dt>当前发布</dt><dd>{run.published_version !== null ? `第 ${run.published_version} 版 · ${run.generation_kind === 'api' ? '有 AI 综述' : '没有 AI 综述'}` : '尚未发布'}</dd></div>
            <div><dt>发布时间</dt><dd>{run.published_at ? shortTime(run.published_at) : '—'}</dd></div>
            <div><dt>已用次数</dt><dd>{run.reserved_attempts} / 5</dd></div>
            <div><dt>下一次</dt><dd>{run.retry?.status === 'pending' && run.retry.next_attempt_at ? shortTime(run.retry.next_attempt_at) : '没有安排'}</dd></div>
            <div><dt>最晚到</dt><dd>{run.retry ? shortTime(run.retry.retry_deadline_at) : '—'}</dd></div>
            {run.preparation && <div><dt>准备阶段</dt><dd>{run.preparation.stage} · 已失败 {run.preparation.failure_count} 次，最近于 {shortTime(run.preparation.last_failed_at)}：{run.preparation.last_error}</dd></div>}
            {firstError && <div><dt>最早的错误</dt><dd>{firstError}</dd></div>}
            {latestError && <div><dt>最近的错误</dt><dd>{latestError}</dd></div>}
          </dl>
          {!run.attempt_history_available ? <p className="digest-run-note">这期没有留下逐次记录，可能早于记录功能上线。</p>
            : <details className="digest-run-attempts"><summary>每次尝试（{run.attempts.length}）</summary><div>{run.attempts.map((attempt) => <AttemptDetail key={attempt.id} attempt={attempt} />)}</div></details>}
          {canRetry && run.retry && <button className="button subtle" disabled={action.busy !== null || !retryEligible(run)} onClick={() => { void retry(run) }}><RefreshCw size={15} className={action.busy === run.digest_key ? 'spin' : ''} />{action.busy === run.digest_key ? '正在安排…' : '提前重试'}</button>}
        </article>
      })}</div> : <div className="empty-state"><div className="empty-icon"><FileText size={25} /></div><h3>还没有运行记录</h3><p>开始生成后，还没发布也能在这里看到进度。</p></div>}</ResourceView>
  </section>
}

function retryEligible(run: DigestRun): boolean {
  return run.can_retry_now && run.reserved_attempts < 5 && run.retry?.status === 'pending'
    && run.state !== 'retry_exhausted'
}

function AttemptDetail({ attempt }: { attempt: DigestGenerationAttempt }) {
  return <section className="digest-run-attempt">
    <h4>{attemptLabels[attempt.status] || attempt.status} · {shortTime(attempt.started_at)}</h4>
    <p>{attempt.finished_at ? `用时 ${Math.max(0, attempt.finished_at - attempt.started_at)} 秒` : '等待本次生成完成'}</p>
    {attempt.error && <p>{attempt.error}</p>}
    {attempt.providers.length ? attempt.providers.map((provider, index) => <dl key={index}>
      <div><dt>接口</dt><dd>{provider.provider || '未记录'}</dd></div>
      <div><dt>模型</dt><dd>{provider.model || '未记录'}</dd></div>
      <div><dt>提示词</dt><dd>{provider.prompt_id ? `${provider.prompt_id}@${provider.prompt_version ?? '?'}` : '未记录'}</dd></div>
      <div><dt>提示词指纹</dt><dd>{provider.prompt_hash || '未记录'}</dd></div>
      <div><dt>模型结果</dt><dd>{attemptLabels[provider.status || ''] || provider.status || '未记录'}{provider.elapsed_ms !== undefined && Number.isFinite(Number(provider.elapsed_ms)) ? ` · ${(Number(provider.elapsed_ms) / 1000).toFixed(1)} 秒` : ''}</dd></div>
      {provider.error && <div><dt>模型错误</dt><dd>{provider.error}</dd></div>}
    </dl>) : <p>没有记录调用了哪个模型，可能还没走到那一步就结束了。</p>}
  </section>
}
