import { useState } from 'react'
import { RefreshCw, Save } from 'lucide-react'
import type { WeatherProviderPolicy } from '../../shared/types'
import { useAction, useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { shortTime } from '../../shared/time'
import { ActionNote } from '../../shared/ui/ActionNote'

const channels: Record<string, string> = { forecast: '十个气象模型', air_quality: '空气质量', current: '实况', minutely: '临近雨雪', alerts: '官方预警', hourly: '逐小时预报', daily: '每日预报与日月', history: '历史实况补齐' }
const statuses: Record<string, string> = { disabled: '已关闭', not_configured: '没有配置', budget_exhausted: '今天的次数用完了', error: '最近一次没取到', awaiting_engine: '等待第一次检查', enabled: '已启用' }

export function WeatherProvidersPanel() {
  const { api, can } = useConsole()
  const canWrite = can('settings:write')
  const resource = useResource('weather-providers', () => api.weatherProviderPolicies())
  // Rows being edited, by channel; everything else shows what is saved.
  const [edited, setEdited] = useState<Record<string, WeatherProviderPolicy>>({})
  const action = useAction()
  const { busy } = action
  const id = (policy: WeatherProviderPolicy) => `${policy.provider}:${policy.kind}`
  const policies = (resource.data?.policies || []).map((policy) => edited[id(policy)] || policy)
  const edit = (policy: WeatherProviderPolicy, patch: Partial<WeatherProviderPolicy>) => setEdited((current) => ({ ...current, [id(policy)]: { ...policy, ...patch } }))
  const save = (policy: WeatherProviderPolicy) => action.run(async () => {
    const saved = await api.updateWeatherProviderPolicy(policy.provider, policy.kind, {
      enabled: Boolean(policy.enabled), interval_seconds: policy.interval_seconds, daily_budget: policy.daily_budget,
    })
    resource.change((current) => ({ ...current, policies: current.policies.map((item) => id(item) === id(policy) ? saved.policy : item) }))
    setEdited((current) => Object.fromEntries(Object.entries(current).filter(([key]) => key !== id(policy))))
    return `${channels[policy.kind] || policy.kind}设置已保存`
  }, id(policy))
  return <section className="provider-policies" aria-label="天气来源用了多少次">
    <h3>天气来源用了多少次</h3>
    {resource.error && <p className="form-error" role="alert">{resource.error}</p>}
    <ActionNote action={action} />
    <div className="provider-policy-list">{policies.map((policy) => {
      const name = `${policy.provider === 'open_meteo' ? 'Open-Meteo' : 'QWeather'} · ${channels[policy.kind] || policy.kind}`
      const valid = Number.isInteger(policy.interval_seconds) && policy.interval_seconds >= 60 && policy.interval_seconds <= 86400 && Number.isInteger(policy.daily_budget) && policy.daily_budget >= 1 && policy.daily_budget <= 10000
      return <form className="provider-policy-row" aria-label={name} key={id(policy)} onSubmit={event => { event.preventDefault(); void save(policy) }}>
        <div className="provider-policy-state"><strong>{name}</strong><span>今日已用 {policy.requests ?? 0} / {policy.daily_budget}</span>{policy.budget_day && <small>按 {policy.budget_day}（世界时）计</small>}<small>{policy.last_request_at ? `最近一次 ${shortTime(policy.last_request_at)}` : '还没有请求'}{policy.status ? ` · ${statuses[policy.status] || policy.status}` : ''}</small>{policy.last_error && <small className="form-error">{policy.last_error}</small>}</div>
        <label className="switch-field"><input aria-label={`${name}启用`} type="checkbox" disabled={!canWrite || busy !== null} checked={Boolean(policy.enabled)} onChange={event => edit(policy, { enabled: event.target.checked })} />启用</label>
        <label>间隔（秒）<input aria-label={`${name}间隔（秒）`} type="number" min="60" max="86400" step="1" value={policy.interval_seconds} disabled={!canWrite || busy !== null} onChange={event => edit(policy, { interval_seconds: Number(event.target.value) })} /></label>
        <label>每日上限<input aria-label={`${name}每日上限`} type="number" min="1" max="10000" step="1" value={policy.daily_budget} disabled={!canWrite || busy !== null} onChange={event => edit(policy, { daily_budget: Number(event.target.value) })} /></label>
        <button type="submit" className="icon-button" aria-label={`保存${name}`} title={`保存${name}`} disabled={!canWrite || busy !== null || !valid}>{busy === id(policy) ? <RefreshCw className="spin" size={17} /> : <Save size={17} />}</button>
      </form>
    })}</div>
  </section>
}
