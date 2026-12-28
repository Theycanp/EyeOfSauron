import { useState } from 'react'
import { History, KeyRound, LogOut, Plus, Save, Shield } from 'lucide-react'
import type { AdminRole, AdminUser } from '../../shared/types'
import { useAction, useConsole, useUnsaved } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { shortTime } from '../../shared/time'
import { ActionNote } from '../../shared/ui/ActionNote'
import { ResourceView } from '../../shared/ui/ResourceView'

const roles: { value: AdminRole; label: string; detail: string }[] = [
  { value: 'admin', label: '管理员', detail: '全部配置、用户和运行操作' },
  { value: 'operator', label: '操作员', detail: '来源、提醒和消息的操作' },
  { value: 'viewer', label: '只读', detail: '只能看' },
]

const actionLabels: Record<string, string> = {
  user_created: '创建账户',
  user_updated: '修改账户',
  password_changed: '重置密码',
  sessions_revoked: '撤销会话',
  login: '登录成功',
  login_failed: '登录失败',
}

type UserEditorProps = {
  user: AdminUser
  current: boolean
  busy: boolean
  run: (work: () => Promise<unknown>, success: string) => Promise<boolean>
}

function UserEditor({ user, current, busy, run }: UserEditorProps) {
  const { api } = useConsole()
  const [name, setName] = useState(user.display_name)
  const [role, setRole] = useState<AdminRole>(user.role)
  const [enabled, setEnabled] = useState(Boolean(user.enabled))
  const [password, setPassword] = useState('')
  useUnsaved(name !== user.display_name || role !== user.role || enabled !== Boolean(user.enabled) || password !== '')

  const resetPassword = async () => {
    if (await run(
      () => api.resetUserPassword(user.id, password),
      '密码已重置，原来登录的设备都要重新登录',
    )) setPassword('')
  }

  return <article className="user-row">
    <div className="user-identity">
      <span className={`user-state ${user.enabled ? 'active' : ''}`} />
      <div>
        <strong>{user.display_name}</strong>
        <small>
          @{user.username} · {user.last_login_at ? `上次登录 ${shortTime(user.last_login_at)}` : '尚未登录'}
          {' · '}{user.active_sessions || 0} 台设备登录着
        </small>
      </div>
      {current && <span className="status-pill info">当前账户</span>}
    </div>
    <div className="user-controls">
      <input aria-label={`${user.username}显示名称`} value={name} onChange={(event) => setName(event.target.value)} maxLength={80} />
      <select aria-label={`${user.username}角色`} value={role} onChange={(event) => setRole(event.target.value as AdminRole)}>
        {roles.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
      </select>
      <label className="compact-toggle">
        <input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />
        <span>启用</span>
      </label>
      <button
        className="icon-button"
        title="保存账户设置"
        aria-label={`保存 ${user.username} 的账户设置`}
        disabled={busy || !name.trim()}
        onClick={() => void run(
          () => api.updateUser(user.id, { display_name: name, role, enabled }),
          '账户设置已保存',
        )}
      ><Save size={16} /></button>
    </div>
    <div className="password-controls">
      <input
        aria-label={`${user.username}新密码`}
        type="password"
        minLength={12}
        maxLength={128}
        value={password}
        onChange={(event) => setPassword(event.target.value)}
        placeholder="设置新密码"
        autoComplete="new-password"
      />
      <button className="button subtle" disabled={busy || password.length < 12} onClick={() => void resetPassword()}>
        <KeyRound size={16} />重置密码
      </button>
      <button
        className="button subtle"
        disabled={busy || (current && (user.active_sessions || 0) <= 1)}
        title={current && (user.active_sessions || 0) <= 1 ? '只有这台设备登录着，退出请用“退出登录”' : undefined}
        onClick={() => void run(() => api.revokeUserSessions(user.id), '这个用户已在所有设备上退出')}
      ><LogOut size={16} />全部退出</button>
    </div>
  </article>
}

export function UsersPage() {
  const { api, userId } = useConsole()
  const accounts = useResource('users', async () => {
    const [{ users = [] }, { audit = [] }] = await Promise.all([api.users(), api.authAudit()])
    return { users, audit }
  })
  const action = useAction()
  const busy = action.busy !== null
  const [username, setUsername] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [password, setPassword] = useState('')
  const [role, setRole] = useState<AdminRole>('viewer')
  useUnsaved(Boolean(username || displayName || password))

  const run = (work: () => Promise<unknown>, success: string) => action.run(async () => {
    await work()
    await accounts.reload()
    return success
  })

  const create = async () => {
    const created = await run(
      () => api.createUser({ username, display_name: displayName || username, password, role }),
      '用户已创建',
    )
    if (created) {
      setUsername('')
      setDisplayName('')
      setPassword('')
      setRole('viewer')
    }
  }

  return <div className="page-stack">
    <ActionNote action={action} />
    <ResourceView resource={accounts} waiting="正在读取用户…">{({ users, audit }) => <>
    <section className="panel">
      <div className="panel-header"><div><h2><Shield size={17} />账户</h2><p>改角色、停用或重置密码后，那个人要重新登录。</p></div></div>
      <div className="user-list">
        {users.map((user) => <UserEditor key={`${user.id}:${user.updated_at}`} user={user} current={user.id === userId} busy={busy} run={run} />)}
      </div>
    </section>
    <section className="panel">
      <div className="panel-header"><div><h2><History size={17} />最近的登录和改动</h2></div></div>
      <div className="auth-audit-list">
        {audit.slice(0, 30).map((item) => <div className="auth-audit-row" key={item.id}>
          <span><strong>{actionLabels[item.action] || item.action}</strong><small>{item.username ? `@${item.username}` : '系统账户'}</small></span>
          <time dateTime={new Date(item.created_at * 1000).toISOString()}>{shortTime(item.created_at)}</time>
        </div>)}
        {audit.length === 0 && <div className="empty-compact">还没有记录</div>}
      </div>
    </section></>}</ResourceView>
    <section className="panel">
      <div className="panel-header"><div><h2><Plus size={17} />新增用户</h2><p>密码至少 12 个字符。</p></div></div>
      <form className="user-create-form" onSubmit={(event) => { event.preventDefault(); void create() }}>
        <label><span>用户名</span><input value={username} onChange={(event) => setUsername(event.target.value)} pattern="[A-Za-z][A-Za-z0-9_.-]{2,31}" autoComplete="off" required /></label>
        <label><span>显示名称</span><input value={displayName} onChange={(event) => setDisplayName(event.target.value)} maxLength={80} /></label>
        <label><span>初始密码</span><input type="password" value={password} onChange={(event) => setPassword(event.target.value)} minLength={12} maxLength={128} autoComplete="new-password" required /></label>
        <label><span>角色</span><select value={role} onChange={(event) => setRole(event.target.value as AdminRole)}>{roles.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}</select></label>
        <button className="button primary" disabled={busy}><Plus size={16} />创建用户</button>
      </form>
    </section>
  </div>
}
