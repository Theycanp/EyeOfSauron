import { CircleAlert } from 'lucide-react'
import type { Action } from '../console'

export function ActionNote({ action }: { action: Action }) {
  if (action.error) return <div className="inline-error" role="alert"><CircleAlert size={17} /><span>{action.error}</span></div>
  return action.message ? <p className="action-message" role="status">{action.message}</p> : null
}
