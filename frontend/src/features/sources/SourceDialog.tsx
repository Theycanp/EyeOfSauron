import { forwardRef, useRef, type ChangeEvent, type Dispatch, type SetStateAction } from 'react'
import { Activity, Check, RefreshCw, ShieldAlert, ShieldCheck, X } from 'lucide-react'
import { ActionNote } from '../../shared/ui/ActionNote'
import type { Action } from '../../shared/console'
import { Modal } from '../../shared/ui/Modal'
import { judgedAsNews, providerRegistry, type ProviderDefinition, type SourceDraft } from './providers'

interface SourceDialogProps {
  draft: SourceDraft
  setDraft: Dispatch<SetStateAction<SourceDraft>>
  action: Action
  dirty: boolean
  onClose: () => void
  onSave: () => void
  onTest: () => void
  onCancelTest: () => void
}

type FieldProps = { draft: SourceDraft; text: (key: keyof SourceDraft) => (event: ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => void; number: (key: keyof SourceDraft) => (event: ChangeEvent<HTMLInputElement>) => void }

export const SourceDialog = forwardRef<HTMLDialogElement, SourceDialogProps>(function SourceDialog({ draft, setDraft, action, dirty, onClose, onSave, onTest, onCancelTest }, ref) {
  const formRef = useRef<HTMLFormElement>(null)
  const provider = providerRegistry[draft.kind]
  const testing = action.busy === 'test'
  const busy = action.busy === 'save'
  const requestClose = () => {
    if (!dirty || window.confirm('放弃尚未保存的来源修改？')) onClose()
  }
  const text: FieldProps['text'] = (key) => (event) => {
    const value = event.target instanceof HTMLInputElement && event.target.type === 'checkbox' ? event.target.checked : event.target.value
    setDraft((current) => ({ ...current, [key]: value }))
  }
  const number: FieldProps['number'] = (key) => (event) => { const value = Number(event.target.value); setDraft((current) => ({ ...current, [key]: value })) }
  const fields = { draft, text, number }
  return <Modal ref={ref} className="wide-modal" labelledBy="source-dialog-title" onRequestClose={requestClose}>
    <form ref={formRef} className="modal-card" onSubmit={(event) => { event.preventDefault(); onSave() }}>
      <header className="modal-header"><div><span className="eyebrow">{provider.label}</span><h2 id="source-dialog-title">{draft.editing ? '修改来源' : '添加来源'}</h2></div>
        <button className="icon-button" type="button" aria-label="关闭来源编辑" onClick={requestClose}><X size={19} /></button></header>
      <div className="modal-body">
        <div className="form-grid two">
          <label><span>名称</span><input value={draft.publisher} onChange={text('publisher')} required placeholder="例如：财政部" /></label>
          <label><span>分组</span><input value={draft.section} onChange={text('section')} required /></label>
        </div>
        <Target {...fields} provider={provider} />
        <NotificationRule {...fields} onReplace={() => setDraft((current) => ({ ...current, notificationMode: 'simple' }))} />
        <label className="switch-field"><input checked={draft.enabled} onChange={text('enabled')} type="checkbox" /><span><strong>保存后启用</strong><small>还没准备好可以先关着</small></span></label>
        <Advanced {...fields} />
        <ActionNote action={action} />
      </div>
      <footer className="dialog-actions split">
        <button className={`button subtle ${testing ? 'danger-text' : ''}`} type="button" disabled={busy} onClick={() => { if (testing) onCancelTest(); else if (formRef.current?.reportValidity()) onTest() }}>{testing ? <X size={17} /> : <Activity size={17} />}{testing ? '停止测试' : '测试连接'}</button>
        <div><button className="button subtle" type="button" onClick={requestClose}>取消</button><button className="button primary" type="submit" disabled={action.busy !== null}>{busy ? <RefreshCw className="spin" size={17} /> : <Check size={17} />}保存来源</button></div>
      </footer>
    </form>
  </Modal>
})

/** Where the source is found; every kind asks for something else. */
function Target({ draft, text, number, provider }: FieldProps & { provider: ProviderDefinition }) {
  const threshold = (key: 'threshold' | 'gap' | 'volume', label: string, unit: string, min: string) => <label><span>{label}</span><div className="input-suffix"><input value={draft[key]} onChange={number(key)} type="number" min={min} step="0.1" required /><span>{unit}</span></div></label>
  switch (draft.kind) {
    case 'rss': return <label><span>{provider.targetLabel}</span><input value={draft.target} onChange={text('target')} type="url" pattern="https://.*" required placeholder="https://example.com/feed.xml" /><small>{provider.targetHint}</small></label>
    case 'official_list': return <>
      <label><span>{provider.targetLabel}</span><input type="url" pattern="https://.*" required value={draft.target} onChange={text('target')} /><small>{provider.targetHint}</small></label>
      <label><span>公告链接目录</span><textarea required value={draft.articleUrlPrefixes} onChange={text('articleUrlPrefixes')} placeholder="https://www.mof.gov.cn/zhengwuxinxi/caizhengxinwen/" /><small>每行一个 HTTPS 目录，以 / 结尾。只收录这些目录下带发布日期的公告。</small></label>
      <label><span>发布日期时区</span><input required value={draft.sourceTimezone} onChange={text('sourceTimezone')} list="timezone-list" /></label>
    </>
    case 'hot_board': return <p className="preservation-note">{draft.target}<br />{provider.targetHint}</p>
    case 'host': return <>
      <label><span>{provider.targetLabel}</span><textarea required value={draft.hostPaths} onChange={text('hostPaths')} /><small>每行一个绝对路径。{provider.targetHint}</small></label>
      <label><span>关键服务</span><textarea value={draft.hostUnits} onChange={text('hostUnits')} placeholder="nginx.service" /><small>每行一个 systemd 单元名。只检查，不会启停服务。</small></label>
      <div className="form-grid two">{([['hostDisk', '磁盘用到百分之几提醒'], ['hostInode', 'inode 用到百分之几提醒'], ['hostMemory', '内存用到百分之几提醒'], ['hostLoad', '1 分钟负载到多少提醒']] as const).map(([key, label]) => <label key={key}><span>{label}</span><input required type="number" min="1" max={key === 'hostLoad' ? undefined : 100} step="0.1" value={draft[key]} onChange={number(key)} /></label>)}</div>
    </>
    case 'youtube': return <label><span>{provider.targetLabel}</span><input value={draft.target} onChange={text('target')} pattern="UC[\w\-]{20,}" required placeholder="UC 开头的频道 ID" /><small>{provider.targetHint}</small></label>
    case 'x': return <label><span>{provider.targetLabel}</span><input value={draft.target} onChange={text('target')} inputMode="numeric" pattern="[0-9]+" required /><small>{provider.targetHint}</small></label>
    case 'market': return <><label><span>{provider.targetLabel}</span><input value={draft.target} onChange={text('target')} required placeholder="AAPL, MSFT, NVDA" /><small>{provider.targetHint}</small></label>
      <div className="form-grid three">{threshold('threshold', '涨跌超过', '%', '0.1')}{threshold('gap', '跳空超过', '%', '0.1')}{threshold('volume', '成交量超过平时', '倍', '1')}</div></>
    case 'imap': return <><div className="form-grid two"><label><span>{provider.targetLabel}</span><input value={draft.target} onChange={text('target')} required placeholder="imap.example.com" /></label><label><span>邮箱文件夹</span><input value={draft.mailbox} onChange={text('mailbox')} required /></label></div>
      <label><span>搜索条件</span><input value={draft.search} onChange={text('search')} required placeholder="ALL" /><small>{provider.targetHint}</small></label></>
  }
}

function NotificationRule({ draft, text, onReplace }: FieldProps & { onReplace: () => void }) {
  const news = judgedAsNews(draft.kind)
  if (draft.originalRule && draft.notificationMode === 'preserve') return <div className="preserve-rule"><ShieldCheck size={19} /><div><strong>保留现在的通知规则</strong><span>改其他内容不会动它。</span></div><button className="button subtle" type="button" onClick={onReplace}>换成关键词</button></div>
  if (draft.notificationMode === 'preserve') return news ? <p className="rule-note">推不推送由重要性判断决定。</p> : null
  return <section className="rule-section">
    <p className="rule-note">{news ? '由重要性判断决定是否推送。只有想“出现某个词就一定告诉我”时才填关键词。' : '不填关键词，每条新内容都会通知。'}</p>
    <div className="form-grid two"><label><span>出现这些词就通知（可以不填）</span><input value={draft.keywords} onChange={text('keywords')} placeholder="用逗号分开" /></label>
      {(!news || draft.keywords.trim()) && <label><span>但有这些词就不通知</span><input value={draft.excludes} onChange={text('excludes')} placeholder="例如：podcast, sponsored" /></label>}</div>
  </section>
}

function Advanced({ draft, text, number }: FieldProps) {
  const feed = draft.kind === 'rss' || draft.kind === 'official_list'
  const credentials = ({
    market: [['apiKeyEnv', 'API Key 环境变量'], ['apiSecretEnv', 'API Secret 环境变量'], ['apiBaseUrl', '市场数据 API 地址']], x: [['bearerTokenEnv', 'Bearer Token 环境变量']],
    imap: [['usernameEnv', '用户名环境变量'], ['passwordEnv', '密码环境变量']],
  } as Partial<Record<SourceDraft['kind'], Array<['apiKeyEnv' | 'apiSecretEnv' | 'apiBaseUrl' | 'bearerTokenEnv' | 'usernameEnv' | 'passwordEnv', string]>>>)[draft.kind]
  return <details className="inline-advanced"><summary>高级选项</summary><div className="advanced-fields">
    {feed && <label><span>保存多少内容</span><select value={draft.contentPolicy} onChange={text('contentPolicy')}><option value="feed_metadata_and_original_link_only">标题、摘要和链接</option>{draft.kind === 'rss' && <option value="feed_full_text_allowed">来源自己给出的全文</option>}<option value="public_document_full_text">打开链接，保存全文</option></select><small>商业媒体请用第一项。</small></label>}
    {draft.contentPolicy === 'public_document_full_text' && feed && <p className="content-policy-warning"><ShieldAlert size={17} /><span>只用于政府、央行、监管机构等公开资料，不要用于付费媒体。</span></p>}
    {feed && <label><span>多久没有新内容算异常（秒）</span><input value={draft.maxContentAgeSeconds} onChange={number('maxContentAgeSeconds')} type="number" min="0" step="1" required /><small>0 表示不检查；86400 是一天。</small></label>}
    {draft.kind === 'market' && <label><span>同一只股票多久提醒一次（秒）</span><input value={draft.cooldown} onChange={number('cooldown')} type="number" min="60" required /></label>}
    {credentials && <><div className="form-grid two">{credentials.map(([key, label]) => <label key={key}><span>{label}</span><input value={draft[key]} onChange={text(key)} required /></label>)}</div>
      <p className="security-note"><ShieldCheck size={17} />这里只填服务器上环境变量的名字，不要填密码或密钥本身。</p></>}
    <label><span>内部标识</span><input value={draft.id} onChange={text('id')} disabled={draft.editing} pattern="[a-z][a-z0-9_\-]{1,63}" required /><small>保存后不能再改。</small></label>
  </div></details>
}
