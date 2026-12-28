import { useState } from 'react'
import { LockKeyhole, RefreshCw, ShieldCheck, UserRoundCog } from 'lucide-react'
import { errorText, type AdminApi } from '../shared/api'
import type { AdminIdentity } from '../shared/types'
import { EyeMark } from '../shared/ui/Brand'

export function Login({ api, onSignedIn }: { api: AdminApi; onSignedIn: (identity: AdminIdentity) => void }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const login = async () => {
    setBusy(true)
    setError('')
    try { onSignedIn((await api.login(username.trim(), password)).user) } catch (failure) { setError(errorText(failure)); setBusy(false) }
  }
  return <div className="login-shell"><div className="argus-field" aria-hidden="true"><span /><span /><span /><span /><span /></div><main className="login-card"><EyeMark size="large" />
    <div className="login-copy"><h1>欢迎回到 EyeOfSauron</h1><p>登录一次，最长 14 天不用再登。</p></div>
    <form className="login-form" onSubmit={(event) => { event.preventDefault(); void login() }}>
      <label htmlFor="admin-username">用户名</label><div className="input-with-icon"><UserRoundCog size={18} /><input id="admin-username" value={username} onChange={(event) => setUsername(event.target.value)} autoComplete="username" autoCapitalize="none" autoFocus required /></div>
      <label htmlFor="admin-password">密码</label><div className="input-with-icon"><LockKeyhole size={18} /><input id="admin-password" value={password} onChange={(event) => setPassword(event.target.value)} type="password" autoComplete="current-password" required /></div>
      {error && <p className="form-error" role="alert">{error}</p>}
      <button className="button primary wide" type="submit" disabled={busy}>{busy ? <RefreshCw className="spin" size={18} /> : <ShieldCheck size={18} />}{busy ? '正在登录…' : '登录'}</button>
    </form></main></div>
}
