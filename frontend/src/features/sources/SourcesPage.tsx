import { useRef, useState } from 'react'
import { ChevronRight, Plus, Search } from 'lucide-react'
import { ApiError } from '../../shared/api'
import type { ManagedSource } from '../../shared/types'
import { useAction, useConsole, useUnsaved } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { goBack, navigate, useRoute } from '../../shared/router'
import { ActionNote } from '../../shared/ui/ActionNote'
import { Link } from '../../shared/ui/Link'
import { ResourceView } from '../../shared/ui/ResourceView'
import { catalogSourceDraft, createSourceDraft, editSourceDraft, ruleForSource, serializeSimpleRule, serializeSource, type SourceDraft } from './providers'
import { SourceCatalog } from './SourceCatalog'
import { SourceDetail } from './SourceDetail'
import { SourceDialog } from './SourceDialog'
import { contribution, deletionDetail, failing, sourceCondition, sourceRows, type SourceRow } from './sourceModel'

const DAYS = 30

export function SourcesPage() {
  const { api, can, confirm } = useConsole()
  const { query } = useRoute()
  const config = useResource('config', () => api.config())
  const report = useResource('source-report', () => api.sourceReport(DAYS), { fresh: 300 })
  const [search, setSearch] = useState('')
  // The open form and the revision it was opened with: saving must not undo a change made meanwhile.
  const [form, setForm] = useState<{ draft: SourceDraft; opened: string; revision: number } | null>(null)
  const dirty = form !== null && JSON.stringify(form.draft) !== form.opened
  useUnsaved(dirty)
  const dialog = useRef<HTMLDialogElement>(null)
  const test = useRef<AbortController | null>(null)
  const page = useAction()
  const editor = useAction()

  const revision = config.data?.revision?.revision ?? -1
  const rules = config.data?.managed.rules || []
  const open = (draft: SourceDraft) => {
    setForm({ draft, opened: JSON.stringify(draft), revision })
    window.setTimeout(() => dialog.current?.showModal(), 0)
  }
  const close = () => { test.current?.abort(); dialog.current?.close(); setForm(null) }
  const reload = () => Promise.all([config.reload(), report.reload()])

  const save = () => editor.run(async () => {
    if (!form) return
    const source = serializeSource(form.draft)
    const rule = serializeSimpleRule(form.draft, source)
    const saved = await api.configMutate('/api/source-bundles', 'POST', form.revision, { source, rule })
    const { originalRule, notificationMode, editing } = form.draft
    if (!rule && originalRule && notificationMode === 'simple') await api.configMutate(`/api/rules/${encodeURIComponent(originalRule.id)}`, 'DELETE', saved.revision ?? -1)
    close()
    await page.run(async () => { await reload(); return `${editing ? '已保存' : '已添加'}，几秒内生效` })
    if (!editing) navigate(hrefTo('sources', null, { source: source.id }), { replace: true, scroll: 'top' })
  }, 'save')
  const runTest = () => editor.run(async () => {
    if (!form) return
    const controller = new AbortController()
    test.current = controller
    try {
      const result = await api.testSource(serializeSource(form.draft), { signal: controller.signal, timeoutMs: 90_000 })
      return `连接成功，读到 ${result.observations} 条，用了 ${(result.elapsed_ms / 1000).toFixed(1)} 秒`
    } catch (failure) {
      if (failure instanceof ApiError && ['request_cancelled', 'job_cancelled'].includes(failure.code || '')) return '已停止测试'
      throw failure
    } finally { test.current = null }
  }, 'test')
  const toggle = (source: ManagedSource) => page.run(async () => {
    await api.configMutate(`/api/sources/${encodeURIComponent(source.id)}/${source.enabled === false ? 'enable' : 'disable'}`, 'POST', revision, {})
    await reload()
    return `${source.enabled === false ? '已启用' : '已停用'}，几秒内生效`
  })
  const remove = async (row: SourceRow) => {
    if (!await confirm({ kind: 'delete', title: `删除“${row.name}”？`, detail: deletionDetail(row.id, rules), confirmLabel: '删除来源' })) return
    if (await page.run(async () => { await api.configMutate(`/api/source-bundles/${encodeURIComponent(row.id)}`, 'DELETE', revision); await reload(); return `已删除“${row.name}”` })) goBack(hrefTo('sources'))
  }

  return <>
    <ActionNote action={page} />
    <ResourceView resource={config} waiting="正在读取监测来源…">{(data) => {
      const sources = data.managed.sources || []
      const rows = sourceRows(sources, data.status?.sources || [], report.data?.items || [])
      const asked = query.get('source')
      const row = asked ? rows.find((item) => item.id === asked) : undefined
      if (row) return <SourceDetail row={row} days={report.data?.days ?? DAYS} busy={page.busy !== null} onToggle={() => { if (row.source) void toggle(row.source) }} onDelete={() => { void remove(row) }}
        onEdit={() => { if (row.source) void page.run(() => { open(editSourceDraft(row.source as ManagedSource, ruleForSource(rules, row.id))); return Promise.resolve() }) }} />
      if (query.get('add') !== null) return <SourceCatalog sources={sources} known={new Set(rows.map((item) => item.id))} onKind={(kind) => open(createSourceDraft(kind))} onFeed={(entry, feed) => open(catalogSourceDraft(entry, feed, sources.map((source) => source.id)))} />
      const needle = search.trim().toLowerCase()
      const shown = rows.filter((item) => !needle || [item.name, item.id, item.section].some((value) => value.toLowerCase().includes(needle)))
      const broken = rows.filter(failing).length
      return <>
        {asked && <p className="quiet-note">没有找到这个来源，可能已经删除。</p>}
        <div className="page-tools"><div className="search-field"><Search size={17} /><input value={search} onChange={(event) => setSearch(event.target.value)} type="search" aria-label="搜索来源" placeholder="搜索来源" /></div>
          {can('sources:write') && <Link className="button primary" href={hrefTo('sources', null, { add: 1 })}><Plus size={18} />添加来源</Link>}</div>
        <p className="result-count">{rows.filter((item) => item.enabled).length} 个在用{broken ? `，${broken} 个现在取不到` : '，都正常'}。下面是最近 {report.data?.days ?? DAYS} 天各自的贡献。</p>
        {report.error && !report.data && <p className="form-error" role="alert">贡献统计没有读到：{report.error}</p>}
        <ul className="read-list panel" aria-label="监测来源">{shown.map((item) => { const condition = sourceCondition(item); return <li key={item.id}><Link className="read-row source-line" href={hrefTo('sources', null, { source: item.id })}>
          <span><strong>{item.name}{item.section && <small>{item.section}</small>}</strong><small>{report.data ? contribution(item.gave) : '正在统计…'}</small></span>
          {condition.tone !== 'positive' && <span className={`status-pill ${condition.tone}`}>{condition.text}</span>}<ChevronRight size={17} /></Link></li> })}</ul>
        {!shown.length && <p className="quiet-note">{needle ? '没有找到，换个词试试。' : '还没有来源。'}</p>}
      </>
    }}</ResourceView>
    {form && <SourceDialog ref={dialog} draft={form.draft} setDraft={(change) => setForm((current) => current && { ...current, draft: typeof change === 'function' ? change(current.draft) : change })} action={editor} dirty={dirty}
      onClose={close} onSave={() => { void save() }} onTest={() => { void runTest() }} onCancelTest={() => test.current?.abort()} />}
  </>
}
