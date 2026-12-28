import { useState, type ChangeEvent } from 'react'
import { RefreshCw, Send } from 'lucide-react'
import type { ManualEventDraft } from '../../shared/types'
import { useAction, useConsole, useUnsaved } from '../../shared/console'
import { hrefTo } from '../../shared/routes'
import { navigate } from '../../shared/router'
import { ActionNote } from '../../shared/ui/ActionNote'

const empty: ManualEventDraft = { title: '', summary: '', importance: 3, region: 'GLOBAL', topic: 'general', source_url: '' }
const importance = ['很低', '低', '普通', '高', '最高']
const regions = [['GLOBAL', '全球'], ['CN', '中国'], ['JP', '日本'], ['US', '美国'], ['EU', '欧洲']]
const topics = [['general', '综合'], ['politics', '政治'], ['economy', '经济'], ['markets', '市场'], ['technology', '科技'], ['security', '安全'], ['health', '健康'], ['weather', '天气'], ['personal', '个人']]

export function AddEventPage() {
  const { api, can, notify } = useConsole()
  const [draft, setDraft] = useState(empty)
  const [sent, setSent] = useState(false)
  useUnsaved(!sent && JSON.stringify(draft) !== JSON.stringify(empty))
  const action = useAction()
  const change = (key: keyof ManualEventDraft) => (event: ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => {
    const value = key === 'importance' ? Number(event.target.value) : event.target.value
    setDraft((current) => ({ ...current, [key]: value }))
  }
  const send = () => action.run(async () => {
    const { alert } = await api.createEvent(draft)
    setSent(true)
    notify('已创建，马上发到手机')
    navigate(hrefTo('messages', alert.id), { replace: true, scroll: 'top' })
  })
  const options = (values: string[][]) => values.map(([value, label]) => <option key={value} value={value}>{label}</option>)
  return <form className="panel settings-form" aria-label="添加事件" onSubmit={(event) => { event.preventDefault(); void send() }}>
    <p>写下的内容会立刻作为一条新闻通知发到手机，也会进入当天的日报候选。</p>
    <label><span>标题</span><input value={draft.title} onChange={change('title')} maxLength={180} required /></label>
    <label><span>详细内容</span><textarea value={draft.summary} onChange={change('summary')} rows={6} maxLength={5000} required /></label>
    <div className="form-grid three">
      <label><span>重要程度</span><select value={draft.importance} onChange={change('importance')}>{options(importance.map((label, index) => [String(index + 1), label]))}</select></label>
      <label><span>地区</span><select value={draft.region} onChange={change('region')}>{options(regions)}</select></label>
      <label><span>主题</span><select value={draft.topic} onChange={change('topic')}>{options(topics)}</select></label>
    </div>
    <label><span>来源链接（可以不填）</span><input value={draft.source_url} onChange={change('source_url')} type="url" inputMode="url" maxLength={2048} placeholder="https://example.com/report" /></label>
    <ActionNote action={action} />
    <div className="dialog-actions"><button className="button primary" type="submit" disabled={!can('events:write') || action.busy !== null || !draft.title.trim() || !draft.summary.trim()}>{action.busy ? <RefreshCw className="spin" size={17} /> : <Send size={17} />}创建并发送</button></div>
  </form>
}
