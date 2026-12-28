import { lazy, Suspense, type ReactNode } from 'react'
import { RefreshCw } from 'lucide-react'
import type { PageId, Route } from '../shared/routes'
import { DigestPage } from '../features/digests/DigestReader'
import { DigestsPage } from '../features/digests/DigestsPage'
import { MaintenancePage } from '../features/maintenance/MaintenancePage'
import { MessagePage } from '../features/messages/MessagePage'
import { MessagesPage } from '../features/messages/MessagesPage'
import { EventPage } from '../features/news/EventPage'
import { NewsPage } from '../features/news/NewsPage'
import { RemindersPage } from '../features/reminders/Reminders'
import { SocialPage } from '../features/social/SocialPage'
import { TodayPage } from '../features/today/TodayPage'
import { WeatherPage } from '../features/weather/WeatherPage'

// Reading comes first; what only maintenance needs is fetched when it is opened.
const AddEventPage = lazy(() => import('../features/maintenance/AddEventPage').then((module) => ({ default: module.AddEventPage })))
const AiPage = lazy(() => import('../features/ai/AiPage').then((module) => ({ default: module.AiPage })))
const AttentionPage = lazy(() => import('../features/attention/AttentionPage').then((module) => ({ default: module.AttentionPage })))
const DigestRunsPage = lazy(() => import('../features/digests/DigestRunsPage').then((module) => ({ default: module.DigestRunsPage })))
const NotificationsPage = lazy(() => import('../features/settings/NotificationsPage').then((module) => ({ default: module.NotificationsPage })))
const SettingsPage = lazy(() => import('../features/settings/SettingsPage').then((module) => ({ default: module.SettingsPage })))
const SourcesPage = lazy(() => import('../features/sources/SourcesPage').then((module) => ({ default: module.SourcesPage })))
const UsersPage = lazy(() => import('../features/users/UsersPage').then((module) => ({ default: module.UsersPage })))

const views: Record<PageId, (item: string | null) => ReactNode> = {
  today: () => <TodayPage />,
  digests: (item) => item ? <DigestPage key={item} digestKey={item} /> : <DigestsPage />,
  news: (item) => item ? <EventPage key={item} eventKey={item} /> : <NewsPage />,
  social: () => <SocialPage />,
  weather: () => <WeatherPage />,
  messages: (item) => item ? <MessagePage key={item} id={item} /> : <MessagesPage />,
  reminders: () => <RemindersPage />,
  maintenance: () => <MaintenancePage />,
  attention: () => <AttentionPage />,
  ai: () => <AiPage />,
  sources: () => <SourcesPage />,
  notifications: () => <NotificationsPage />,
  'digest-runs': () => <DigestRunsPage />,
  'add-event': () => <AddEventPage />,
  settings: () => <SettingsPage />,
  users: () => <UsersPage />,
}

export function Page({ route }: { route: Route }) {
  return <Suspense fallback={<div className="loading-state" role="status"><RefreshCw className="spin" size={24} />正在打开…</div>}>{views[route.page](route.item)}</Suspense>
}
