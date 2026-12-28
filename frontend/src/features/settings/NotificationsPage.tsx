import { NotificationTopicsPanel } from './NotificationTopicsPanel'
import { UndeliveredPanel } from './UndeliveredPanel'

export function NotificationsPage() {
  return <div className="page-stack"><UndeliveredPanel /><NotificationTopicsPanel /></div>
}
