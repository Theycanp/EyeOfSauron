import type { FormEvent } from 'react'
import { BellRing, RefreshCw } from 'lucide-react'
import type { WeatherAlertSettings } from '../../shared/types'
import { useAction, useConsole, useDraft } from '../../shared/console'
import { ActionNote } from '../../shared/ui/ActionNote'

export function WeatherAlertForm({ settings, onSaved }: { settings: WeatherAlertSettings; onSaved: (saved: WeatherAlertSettings) => void }) {
  const { api, can } = useConsole()
  const draft = useDraft(settings, settings.revision)
  const action = useAction()
  const value = draft.value || settings
  const locked = !can('settings:write')
  const edit = (change: Partial<WeatherAlertSettings>) => draft.edit({ ...value, ...change })
  const save = (event: FormEvent) => {
    event.preventDefault()
    void action.run(async () => {
      onSaved((await api.saveWeatherSettings(value)).settings)
      draft.reset()
      return '提醒设置已保存。'
    })
  }
  return <form className="weather-settings" aria-label="提醒设置" onSubmit={save}>
    <div className="weather-section-heading"><BellRing size={19} /><h3>提醒设置</h3></div>
    <div className="weather-alert-grid">
      <label className="switch-field"><input type="checkbox" checked={value.evening_enabled} disabled={locked} onChange={(event) => edit({ evening_enabled: event.target.checked })} /><span><strong>晚间提醒</strong><small>明天有雨雪、降温、大风、高温或污染时才发</small></span></label>
      <label><span>晚间提醒时间</span><input type="time" required value={value.evening_time} disabled={locked || !value.evening_enabled} onChange={(event) => edit({ evening_time: event.target.value })} /></label>
      <label className="switch-field"><input type="checkbox" checked={value.nowcast_enabled} disabled={locked} onChange={(event) => edit({ nowcast_enabled: event.target.checked })} /><span><strong>雨雪马上开始时提醒</strong><small>一小时内开始，每场只提醒一次，变大再提醒</small></span></label>
      <label><span>比前一天降多少度算降温（℃）</span><input type="number" min={4} max={15} step={1} required value={value.cold_drop} disabled={locked} onChange={(event) => edit({ cold_drop: Number(event.target.value) })} /></label>
    </div>
    <fieldset className="quiet-hours"><legend>夜间静音（新闻和天气共用）</legend>
      <label className="switch-field"><input type="checkbox" checked={value.quiet_enabled} disabled={locked} onChange={(event) => edit({ quiet_enabled: event.target.checked })} /><span><strong>夜里只收不响</strong><small>{value.quiet_enabled ? '新闻早上用一条“昨夜要闻”告诉你；大到该叫醒你的事、大雨、下雪和黄色以上官方预警照常响' : '现在是关的：夜里的消息和白天一样，马上响'}</small></span></label>
      {value.quiet_enabled && <div className="weather-alert-grid">
        <label><span>从</span><input type="time" aria-label="安静时间从" required value={value.quiet_start} disabled={locked} onChange={(event) => edit({ quiet_start: event.target.value })} /></label>
        <label><span>到</span><input type="time" aria-label="安静时间到" required value={value.quiet_end} disabled={locked} onChange={(event) => edit({ quiet_end: event.target.value })} /></label>
      </div>}
    </fieldset>
    <ActionNote action={action} />
    <div className="weather-footer"><span /><button className="button primary" type="submit" disabled={action.busy !== null || locked || !draft.dirty}>{action.busy ? <RefreshCw className="spin" size={17} /> : <BellRing size={17} />}保存提醒设置</button></div>
  </form>
}
