import { useState, type FormEvent } from 'react'
import { BellRing, RefreshCw } from 'lucide-react'
import type { AdminApi } from '../../shared/api'
import type { WeatherAlertSettings } from '../../shared/types'

interface Props { api: AdminApi; canWrite: boolean; settings: WeatherAlertSettings; onSaved: () => void }

export function WeatherAlertForm({ api, canWrite, settings, onSaved }: Props) {
  const [draft, setDraft] = useState(settings)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const save = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true); setMessage(''); setError('')
    try {
      const result = await api.saveWeatherSettings(draft)
      setDraft(result.settings)
      setMessage('提醒设置已保存。')
      onSaved()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存失败')
    } finally { setBusy(false) }
  }
  return <form className="weather-settings" aria-label="提醒设置" onSubmit={event => { void save(event) }}>
    <div className="weather-section-heading"><BellRing size={19} /><h3>提醒设置</h3></div>
    <div className="weather-alert-grid">
      <label className="switch-field"><input type="checkbox" checked={draft.evening_enabled} disabled={!canWrite} onChange={event => setDraft({ ...draft, evening_enabled: event.target.checked })} /><span><strong>晚间提醒</strong><small>明天有雨雪、降温、大风、高温或污染时才发</small></span></label>
      <label><span>晚间提醒时间</span><input type="time" required value={draft.evening_time} disabled={!canWrite || !draft.evening_enabled} onChange={event => setDraft({ ...draft, evening_time: event.target.value })} /></label>
      <label className="switch-field"><input type="checkbox" checked={draft.nowcast_enabled} disabled={!canWrite} onChange={event => setDraft({ ...draft, nowcast_enabled: event.target.checked })} /><span><strong>雨雪马上开始时提醒</strong><small>一小时内开始，每场只提醒一次，变大再提醒</small></span></label>
      <label><span>比前一天降多少度算降温（℃）</span><input type="number" min={4} max={15} step={1} required value={draft.cold_drop} disabled={!canWrite} onChange={event => setDraft({ ...draft, cold_drop: Number(event.target.value) })} /></label>
      <label><span>夜间静音从</span><input type="time" required value={draft.quiet_start} disabled={!canWrite} onChange={event => setDraft({ ...draft, quiet_start: event.target.value })} /></label>
      <label><span>到</span><input type="time" required value={draft.quiet_end} disabled={!canWrite} onChange={event => setDraft({ ...draft, quiet_end: event.target.value })} /></label>
    </div>
    <p className="weather-chart-note">静音时段内，小雨和蓝色预警不响铃；大雨、下雪和黄色以上官方预警照常提醒。</p>
    {error && <div className="form-error" role="alert">{error}</div>}
    {message && <div className="weather-feedback" role="status">{message}</div>}
    <div className="weather-footer"><span /><button className="button primary" type="submit" disabled={busy || !canWrite}>{busy ? <RefreshCw className="spin" size={17} /> : <BellRing size={17} />}保存提醒设置</button></div>
  </form>
}
