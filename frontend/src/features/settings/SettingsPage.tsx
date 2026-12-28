import { useState, type ReactNode } from 'react'
import { CalendarRange, Check, ChevronRight, FileClock, FileText, Globe2, History, Network, Palette, Settings2, Smartphone } from 'lucide-react'
import type { AnalysisConfig, ConfigResponse, ConfigRevision, DigestConfig, ReviewSettings } from '../../shared/types'
import { useAction, useConsole, useDraft, type Draft } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { chooseRise, chooseTheme, useRise, useTheme, type RiseColour, type ThemeChoice } from '../../shared/theme'
import { shortTime } from '../../shared/time'
import { ActionNote } from '../../shared/ui/ActionNote'
import { DraftActions } from '../../shared/ui/DraftActions'
import { Link } from '../../shared/ui/Link'
import { ResourceView } from '../../shared/ui/ResourceView'
import { digestDefaults, regionLabel, regionWeights } from './settingsModel'

export function SettingsPage() {
  const { api } = useConsole()
  const config = useResource('config', () => api.config())
  return <div className="page-stack settings-page">
    <Appearance />
    <Installation />
    <Reviews />
    <ResourceView resource={config} waiting="正在读取设置…">{(data) => <ServerSettings config={data} reload={config.reload} />}</ResourceView>
  </div>
}

function Card({ title, icon: Icon, hint, children }: { title: string; icon: typeof Palette; hint?: string; children: ReactNode }) {
  return <section className="panel settings-panel" aria-label={title}><div className="panel-header"><div><h2><Icon size={17} />{title}</h2>{hint && <p>{hint}</p>}</div></div><div className="settings-form">{children}</div></section>
}

function Appearance() {
  const [theme, rise] = [useTheme(), useRise()]
  const themes: Array<[ThemeChoice, string]> = [['system', '跟随系统'], ['light', '浅色'], ['dark', '深色']]
  const colours: Array<[RiseColour, string]> = [['red', '红涨绿跌'], ['green', '绿涨红跌']]
  return <Card title="外观" icon={Palette}>
    <div className="segmented" role="group" aria-label="外观">{themes.map(([value, label]) => <button key={value} aria-pressed={theme === value} onClick={() => chooseTheme(value)}>{label}</button>)}</div>
    <div className="segmented" role="group" aria-label="行情颜色">{colours.map(([value, label]) => <button key={value} aria-pressed={rise === value} onClick={() => chooseRise(value)}>{label}</button>)}</div>
  </Card>
}

function Reviews() {
  const { api, can } = useConsole()
  const settings = useResource('review-settings', async () => (await api.reviewSettings()).settings)
  const action = useAction()
  const kinds: Array<[keyof ReviewSettings, string]> = [['weekly', '每周一早上发周报'], ['monthly', '每月 1 日早上发月报']]
  return <Card title="周报和月报" icon={CalendarRange} hint="从这段时间的重要新闻里找出单看日报看不出来的变化，8:30 发到手机。"><ResourceView resource={settings} waiting="正在读取…">{(data) => <>
    {kinds.map(([kind, label]) => <label key={kind} className="switch-field"><input type="checkbox" checked={data[kind]} disabled={action.busy !== null || !can('settings:write')} onChange={(event) => { const on = event.target.checked; void action.run(async () => { const saved = await api.saveReviewSettings({ [kind]: on }); settings.change(() => saved.settings); return '已保存' }) }} /><span><strong>{label}</strong></span></label>)}
    <ActionNote action={action} /></>}</ResourceView></Card>
}

function Installation() {
  const installed = window.matchMedia?.('(display-mode: standalone)').matches
  return <Card title="装到手机桌面" icon={Smartphone}>{installed ? <p>已经装好了，现在就是从桌面打开的。</p> : <>
    <p>装好以后像普通应用一样打开，点通知也会用这个窗口，不会越开越多。</p>
    <p><strong>安卓（Chrome）：</strong>点右上角的 ⋮，选“添加到主屏幕”，再点“安装”。</p>
    <p><strong>苹果（Safari）：</strong>点下面的分享按钮，选“添加到主屏幕”。</p></>}</Card>
}

/** The server keeps every field that is not sent, so only what was changed travels. It wants to hear each time whether the whole is on. */
function useSection<T extends object>(path: string, saved: T, enabled: boolean, revision: number, reload: () => Promise<boolean>): { draft: Draft<T>; value: T; edit: (patch: Partial<T>) => void; action: ReturnType<typeof useAction>; save: () => void } {
  const { api } = useConsole()
  const draft = useDraft(saved, revision)
  const action = useAction()
  const value = draft.value ?? saved
  return {
    draft, value, action, edit: (patch) => draft.edit({ ...value, ...patch }),
    save: () => void action.run(async () => {
      const changed = Object.fromEntries(Object.entries(value).filter(([name, now]) => JSON.stringify(now) !== JSON.stringify(saved[name as keyof T])))
      await api.configMutate(path, 'POST', draft.revision, { enabled, ...changed })
      await reload()
      draft.reset()
      return '已保存，几秒内生效'
    }),
  }
}

function ServerSettings({ config, reload }: { config: ConfigResponse; reload: () => Promise<boolean> }) {
  const { can } = useConsole()
  const locked = !can('settings:write')
  const revision = config.revision?.revision ?? -1
  const analysis = config.managed.analysis || {}
  const digest = config.managed.digest || {}
  return <>
    <DigestSettings stored={digest} revision={revision} locked={locked} reload={reload} />
    <Link className="panel setting-link" href={hrefTo('weather')}><span>安静时间<small>新闻和天气共用，在“天气”页最下面的设置里改</small></span><ChevronRight size={17} /></Link>
    <RegionSettings stored={analysis} revision={revision} locked={locked} reload={reload} />
    <details className="fold"><summary><Settings2 size={17} />接口、历史和高级设置</summary><div className="fold-body">
      <InterfaceSettings stored={analysis} revision={revision} locked={locked} reload={reload} />
      <Revisions current={revision} locked={locked} reload={reload} />
      <AdvancedJson revision={revision} locked={locked} reload={reload} />
    </div></details>
  </>
}

interface SectionProps<T> { stored: T; revision: number; locked: boolean; reload: () => Promise<boolean> }

function DigestSettings({ stored, revision, locked, reload }: SectionProps<DigestConfig>) {
  const { draft, value, edit, action, save } = useSection('/api/digest-config', { ...digestDefaults, ...stored }, Boolean(stored.enabled), revision, reload)
  return <Card title="日报" icon={FileText}>
    <label className="switch-field"><input type="checkbox" checked={Boolean(value.enabled)} disabled={locked} onChange={(event) => edit({ enabled: event.target.checked })} /><span><strong>每天生成日报</strong></span></label>
    <label className="switch-field"><input type="checkbox" checked={Boolean(value.notify)} disabled={locked || !value.enabled} onChange={(event) => edit({ notify: event.target.checked })} /><span><strong>生成后发到手机</strong></span></label>
    <label className="switch-field"><input type="checkbox" checked={value.api_summary !== false} disabled={locked || !value.enabled} onChange={(event) => edit({ api_summary: event.target.checked })} /><span><strong>开头由 AI 写综述</strong><small>AI 没有回应时先发没有综述的日报，五小时内再补</small></span></label>
    <div className="form-grid two"><label><span>生成时间</span><input type="time" value={value.daily_time} disabled={locked} onChange={(event) => edit({ daily_time: event.target.value })} /></label>
      <label><span>最多多少条</span><input type="number" min="1" max="100" value={value.item_limit} disabled={locked} onChange={(event) => edit({ item_limit: Number(event.target.value) })} /><small>实际条数看当天有多少重要的事</small></label></div>
    <details className="inline-advanced"><summary>时区和网址</summary><div className="advanced-fields">
      <label><span>时区</span><input value={value.timezone} list="timezone-list" disabled={locked} onChange={(event) => edit({ timezone: event.target.value })} /></label>
      <label><span>这个后台的网址</span><input type="url" value={value.public_base_url} disabled={locked} onChange={(event) => edit({ public_base_url: event.target.value })} placeholder="https://eos.example.com" /><small>通知里的链接用它；要发到手机就必须填。</small></label></div></details>
    <DraftActions draft={draft} action={action} label="保存日报设置" locked={locked} onSave={save} />
  </Card>
}

function RegionSettings({ stored, revision, locked, reload }: SectionProps<AnalysisConfig>) {
  const { draft, value, edit, action, save } = useSection('/api/analysis', { region_weights: regionWeights(stored) }, Boolean(stored.enabled), revision, reload)
  return <Card title="更关心哪里" icon={Globe2} hint="数字越大，那里的事越容易进日报。1 到 5。">
    <div className="weight-grid">{Object.entries(value.region_weights).map(([region, weight]) => <label key={region}><span>{regionLabel(region)}</span><input type="number" min="1" max="5" aria-label={regionLabel(region)} value={weight} disabled={locked} onChange={(event) => edit({ region_weights: { ...value.region_weights, [region]: Number(event.target.value) } })} /></label>)}</div>
    <DraftActions draft={draft} action={action} label="保存地区偏好" locked={locked} onSave={save} />
  </Card>
}

function InterfaceSettings({ stored, revision, locked, reload }: SectionProps<AnalysisConfig>) {
  const { draft, value, edit, action, save } = useSection('/api/analysis', {
    enabled: Boolean(stored.enabled), api_enabled: Boolean(stored.api_enabled), api_base_url: stored.api_base_url || '', api_key_env: stored.api_key_env || '',
  }, Boolean(stored.enabled), revision, reload)
  return <Card title="AI 接口" icon={Network}>
    <label className="switch-field"><input type="checkbox" checked={value.enabled && value.api_enabled} disabled={locked} onChange={(event) => edit(event.target.checked ? { enabled: true, api_enabled: true } : { api_enabled: false })} /><span><strong>使用 AI 接口</strong><small>关掉后只用规则判断</small></span></label>
    <label><span>接口地址</span><input type="url" value={value.api_base_url} disabled={locked} onChange={(event) => edit({ api_base_url: event.target.value })} placeholder="https://api.example.com/v1" /></label>
    <div><label><span>密钥所在的环境变量</span><input value={value.api_key_env} disabled={locked} onChange={(event) => edit({ api_key_env: event.target.value.toUpperCase() })} placeholder="API_KEY_ENV" /><small>只填变量名，不要填密钥本身。</small></label></div>
    <Link className="setting-link" href={hrefTo('ai')}><span>用哪个模型<small>在“AI 模型”页里选</small></span><ChevronRight size={17} /></Link>
    <DraftActions draft={draft} action={action} label="保存接口设置" locked={locked} onSave={save} />
  </Card>
}

const FIRST = 8

function Revisions({ current, locked, reload }: { current: number; locked: boolean; reload: () => Promise<boolean> }) {
  const { api, confirm } = useConsole()
  const history = useResource(`revisions:${current}`, async () => (await api.revisions()).revisions || [])
  const action = useAction()
  const [all, setAll] = useState(false)
  const restore = async (revision: ConfigRevision) => {
    if (!await confirm({ kind: 'rollback', title: `恢复到第 ${revision.revision} 版？`, detail: '会以那一版的内容存成新的一版，历史不会丢。', confirmLabel: '恢复' })) return
    await action.run(async () => { await api.configMutate(`/api/revisions/${revision.revision}/rollback`, 'POST', current, {}); await reload(); return `已恢复到第 ${revision.revision} 版的内容，几秒内生效` })
  }
  return <Card title="配置历史" icon={History} hint="来源、规则、日报和通知设置的每一次修改。">
    <ActionNote action={action} />
    <ResourceView resource={history}>{(revisions) => revisions.length ? <ul className="revision-list">{(all ? revisions : revisions.slice(0, FIRST)).map((revision) => <li key={revision.revision}>
      <div><strong>第 {revision.revision} 版{revision.revision === current && <span className="status-pill positive"><Check size={13} />现在用的</span>}</strong><p>{revision.reason || '修改设置'}</p><small>{shortTime(revision.created_at)} · {revision.actor}</small></div>
      {revision.revision !== current && <button className="button subtle" disabled={locked || action.busy !== null} onClick={() => { void restore(revision) }}>恢复</button>}</li>)}
      {!all && revisions.length > FIRST && <li><button className="text-button" onClick={() => setAll(true)}>显示全部 {revisions.length} 版</button></li>}</ul> : <p>还没有修改过。</p>}</ResourceView>
  </Card>
}

const examples = {
  sources: { id: 'custom_source', kind: 'rss', publisher: '自定义来源', section: 'News', dedupe_scope: 'custom', url: 'https://example.com/feed.xml', allowed_hosts: ['example.com'], enabled: false, poll_interval_seconds: 300, request_timeout_seconds: 20, request_attempts: 3, retry_base_seconds: 2, max_response_bytes: 2_097_152, settings: {} },
  rules: { id: 'custom_notify', kind: 'weighted_text', source_ids: ['custom_source'], threshold: 1, max_item_age_seconds: 86_400, notification_title: '自定义提醒', priority: 3, tags: ['bell'], patterns: [{ label: '关键词', regex: '(?i)example', title_weight: 2, summary_weight: 1 }] },
}

function AdvancedJson({ revision, locked, reload }: { revision: number; locked: boolean; reload: () => Promise<boolean> }) {
  const { api } = useConsole()
  const [kind, setKind] = useState<keyof typeof examples>('sources')
  // Begins empty; the draft remembers the revision it was started from and lets go of it when emptied.
  const text = useDraft('', revision)
  const action = useAction()
  const save = () => action.run(async () => {
    let value: unknown
    try { value = JSON.parse(text.value || '') } catch { throw new Error('这不是完整的 JSON，请检查括号和引号') }
    await api.configMutate(`/api/${kind}`, 'POST', text.revision, value)
    await reload()
    text.reset()
    return '已保存，几秒内生效'
  })
  return <Card title="高级 JSON" icon={FileClock} hint="上面的表单做不到时才用。一次一个来源或规则。">
    <div className="form-grid two"><label><span>这是什么</span><select value={kind} onChange={(event) => setKind(event.target.value as keyof typeof examples)}><option value="sources">来源</option><option value="rules">通知规则</option></select></label>
      <div className="field-action"><button className="button subtle" type="button" onClick={() => text.edit(JSON.stringify(examples[kind], null, 2))}>放一个例子进来</button></div></div>
    <label><span>JSON</span><textarea className="code-input" rows={12} spellCheck={false} value={text.value || ''} onChange={(event) => text.edit(event.target.value)} /></label>
    <DraftActions draft={text} action={action} label="保存 JSON" locked={locked} onSave={() => { void save() }} />
  </Card>
}
