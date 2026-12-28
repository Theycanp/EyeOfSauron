import { BellRing, BrainCircuit, CalendarSync, CloudSun, FileText, Flame, House, Inbox, Newspaper, Radar, Send, Settings2, ShieldCheck, SquarePen, UserRoundCog, Wrench, type LucideIcon } from 'lucide-react'
import type { PageId } from '../shared/routes'

export const icons: Record<PageId, LucideIcon> = {
  today: House, digests: FileText, news: Newspaper, social: Flame, weather: CloudSun, messages: Inbox, reminders: BellRing, maintenance: Wrench,
  attention: ShieldCheck, ai: BrainCircuit, sources: Radar, notifications: Send, 'digest-runs': CalendarSync, 'add-event': SquarePen, settings: Settings2, users: UserRoundCog,
}
