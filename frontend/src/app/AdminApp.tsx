import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { CircleAlert, RefreshCw, ShieldCheck, WifiOff, X } from 'lucide-react'
import { AdminApi, ApiError, errorText } from '../shared/api'
import { ConsoleContext, type Console } from '../shared/console'
import { ResourceCache } from '../shared/resource'
import { guardLeaving } from '../shared/router'
import type { AdminIdentity } from '../shared/types'
import { ConfirmDialog, type Confirmation } from '../shared/ui/ConfirmDialog'
import { Login } from './Login'
import { Shell } from './Shell'

type Toast = { id: number; text: string; tone: 'success' | 'error' }
type Session = { state: 'checking' } | { state: 'unreachable'; reason: string } | { state: 'out' } | { state: 'in'; identity: AdminIdentity }

export default function AdminApp() {
  const [session, setSession] = useState<Session>({ state: 'checking' })
  const signedOut = useCallback(() => setSession({ state: 'out' }), [])
  const api = useMemo(() => new AdminApi(signedOut), [signedOut])
  const check = useCallback(async () => {
    try {
      const { user } = await api.session()
      setSession({ state: 'in', identity: user })
    } catch (failure) {
      // Only the server can say that nobody is signed in; anything else means it was not reached.
      if (!(failure instanceof ApiError && failure.status === 401)) setSession({ state: 'unreachable', reason: errorText(failure) })
    }
  }, [api])
  useEffect(() => {
    const timer = window.setTimeout(() => { void check() }, 0)
    return () => window.clearTimeout(timer)
  }, [check])
  const unreachable = session.state === 'unreachable'
  useEffect(() => {
    if (!unreachable) return
    const again = () => { if (document.visibilityState === 'visible') void check() }
    const timer = window.setInterval(again, 15_000)
    window.addEventListener('online', again)
    document.addEventListener('visibilitychange', again)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('online', again)
      document.removeEventListener('visibilitychange', again)
    }
  }, [check, unreachable])

  if (session.state === 'checking') return <div className="loading-state full-page" role="status"><RefreshCw className="spin" size={24} />正在打开…</div>
  if (session.state === 'unreachable') return <section className="empty-state full-page" role="alert"><div className="empty-icon"><WifiOff size={29} /></div><h3>连接不上服务器</h3><p>{session.reason}。恢复后会自动打开，不用重新登录。</p><button className="button primary" onClick={() => { void check() }}><RefreshCw size={17} />现在重试</button></section>
  if (session.state === 'out') return <Login api={api} onSignedIn={(identity) => setSession({ state: 'in', identity })} />
  return <SignedIn key={session.identity.username} api={api} identity={session.identity} onSignedOut={signedOut} />
}

function SignedIn({ api, identity, onSignedOut }: { api: AdminApi; identity: AdminIdentity; onSignedOut: () => void }) {
  const [cache] = useState(() => new ResourceCache())
  const [toast, setToast] = useState<Toast | null>(null)
  const [question, setQuestion] = useState<Confirmation | null>(null)
  const answer = useRef<((yes: boolean) => void) | null>(null)
  const questionDialog = useRef<HTMLDialogElement>(null)
  const unsaved = useRef(new Set<string>())

  const hasUnsaved = useCallback(() => unsaved.current.size > 0, [])

  const reply = (yes: boolean) => { questionDialog.current?.close(); answer.current?.(yes); answer.current = null }
  const console = useMemo<Console>(() => ({
    api, cache, userId: identity.id,
    can: (permission) => identity.permissions.includes(permission),
    notify: (text, tone = 'success') => setToast({ id: Date.now(), text, tone }),
    confirm: (next) => new Promise((resolve) => {
      answer.current?.(false)
      answer.current = resolve
      setQuestion(next)
      questionDialog.current?.showModal()
    }),
    signOut: () => { void api.logout().catch(() => undefined).finally(onSignedOut) },
    setUnsaved: (form, state) => { if (state) unsaved.current.add(form); else unsaved.current.delete(form) },
  }), [api, cache, identity, onSignedOut])

  useEffect(() => {
    const beforeUnload = (event: BeforeUnloadEvent) => { if (hasUnsaved()) event.preventDefault() }
    window.addEventListener('beforeunload', beforeUnload)
    const release = guardLeaving(() => !hasUnsaved() || window.confirm('有修改还没有保存，离开就没有了。要离开吗？'))
    return () => { window.removeEventListener('beforeunload', beforeUnload); release() }
  }, [hasUnsaved])
  useEffect(() => {
    if (!toast) return
    const timer = window.setTimeout(() => setToast((current) => current?.id === toast.id ? null : current), 4_200)
    return () => window.clearTimeout(timer)
  }, [toast])

  return <ConsoleContext value={console}>
    <Shell name={identity.display_name} hasUnsaved={hasUnsaved} />
    <ConfirmDialog ref={questionDialog} confirmation={question} busy={false} onCancel={() => reply(false)} onConfirm={() => reply(true)} />
    <datalist id="timezone-list"><option value="Asia/Shanghai" /><option value="Asia/Hong_Kong" /><option value="Asia/Tokyo" /><option value="UTC" /><option value="America/New_York" /><option value="Europe/London" /></datalist>
    {toast && <div className={`toast ${toast.tone}`} role={toast.tone === 'error' ? 'alert' : 'status'}>{toast.tone === 'success' ? <ShieldCheck size={19} /> : <CircleAlert size={19} />}<span>{toast.text}</span><button aria-label="关闭提示" onClick={() => setToast(null)}><X size={15} /></button></div>}
  </ConsoleContext>
}
