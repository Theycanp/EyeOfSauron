import type { ReactNode } from 'react'
import { AlertTriangle, BellRing, CalendarClock, ChevronRight, CloudSun, FileText, Flame, LineChart, Newspaper, Plus, Send, type LucideIcon } from 'lucide-react'
import type { TodayEvent, TodayResponse } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { dateHeading, shortTime } from '../../shared/time'
import { Link } from '../../shared/ui/Link'
import { ResourceView } from '../../shared/ui/ResourceView'
import { MessageRow } from '../messages/MessageRow'
import { ProblemList } from './ProblemList'

export function TodayPage() {
  const { api } = useConsole()
  const today = useResource('today', () => api.today(), { every: 120 })
  return <ResourceView resource={today} waiting="正在读取今天的内容…">{(data) => <TodayContent today={data} />}</ResourceView>
}

function Section({ area, title, icon: Icon, href, all, children }: { area: string; title: string; icon: LucideIcon; href: string; all: string; children: ReactNode }) {
  return <section className={`today-section today-${area}`} aria-label={title}>
    <header><h2><Icon size={17} />{title}</h2><Link className="text-button" href={href}>{all}<ChevronRight size={15} /></Link></header>
    {children}
  </section>
}

function TodayContent({ today }: { today: TodayResponse }) {
  const { weather, digest } = today
  const others = today.events.filter((event) => !event.pushed)
  // On a phone the two columns dissolve into one: weather first, then the news (see .today in the style sheet).
  return <><ProblemList problems={today.problems} /><div className="today">
    <div className="today-main">
    <Section area="pushes" title="推送给你的" icon={Send} href={hrefTo('messages')} all="全部消息">
      {today.pushes.length ? <ul className="read-list">{today.pushes.map((message) => <MessageRow key={message.id} message={message} />)}</ul>
        : <p className="quiet-note">过去 24 小时没有需要打断你的事。</p>}
    </Section>
    <Section area="events" title={today.pushes.length ? '其他重要的事' : '重要的事'} icon={Newspaper} href={hrefTo('news')} all="全部新闻">
      {others.length ? <ul className="read-list">{others.map((event) => <EventRow key={event.event_key} event={event} />)}</ul>
        : <p className="quiet-note">今天还没有其他重要的事。</p>}
    </Section>
    </div>
    <div className="today-side">
    {weather && <section className="today-section today-weather" aria-label="天气"><Link className="today-weather-card" href={hrefTo('weather')}>
      <CloudSun size={26} /><div><strong>{weather.title}</strong>{weather.lines.map((line) => <p key={line}>{line}</p>)}
        {weather.warnings.map((warning) => <p className="today-warning" key={warning.title}><AlertTriangle size={15} />{warning.title}，到 {shortTime(warning.ends_at)}</p>)}
        <small>{weather.place} · {shortTime(weather.as_of)} 更新</small></div><ChevronRight size={18} />
    </Link></section>}
    {digest && <Section area="digest" title="日报" icon={FileText} href={hrefTo('digests')} all="往期">
      <Link className="read-row today-digest-row" href={hrefTo('digests', digest.digest_key)}><strong>{dateHeading(digest.date)}</strong>
        <ol>{digest.headlines.map((headline) => <li key={headline}>{headline}</li>)}</ol></Link>
    </Section>}
    {today.social.length > 0 && <Section area="social" title="社会热点" icon={Flame} href={hrefTo('social')} all="全部热点">
      <ul className="read-list">{today.social.map((topic) => <li key={topic.key}><Link className="read-row" href={hrefTo('social')}><strong>{topic.title}</strong>{topic.reason && <p>{topic.reason}</p>}</Link></li>)}</ul>
    </Section>}
    {today.markets.length > 0 && <section className="today-section" aria-label="行情">
      <header><h2><LineChart size={17} />行情</h2></header>
      <div className="market-groups">{today.markets.map((group) => <div key={group.id}>
        <h3 id={`market-${group.id}`}>{group.name}</h3>
        <ul aria-labelledby={`market-${group.id}`}>{group.items.map((item) => <li key={item.name} className={item.unusual ? 'unusual' : undefined}>
          <span>{item.name}</span><strong>{item.price}</strong> <small>{item.change}</small></li>)}</ul>
      </div>)}</div>
    </section>}
    {today.agenda.length > 0 && <section className="today-section" aria-label="接下来">
      <header><h2><CalendarClock size={17} />接下来</h2></header>
      <ul className="agenda-list">{today.agenda.map((item) => <li key={`${item.when} ${item.text}`}><time>{item.when}</time> <span>{item.text}</span></li>)}</ul>
    </section>}
    <Section area="reminders" title="提醒" icon={BellRing} href={hrefTo('reminders')} all="管理">
      {today.reminders.length > 0 && <ul className="read-list">{today.reminders.map((reminder) => <li key={reminder.id}><Link className="read-row one-line" href={hrefTo('reminders')}><strong>{reminder.title}</strong><time>{shortTime(reminder.next_at)}</time></Link></li>)}</ul>}
      <Link className="button subtle today-new-reminder" href={hrefTo('reminders', null, { new: 1 })}><Plus size={17} />新建提醒</Link>
    </Section>
    </div>
  </div></>
}

function EventRow({ event }: { event: TodayEvent }) {
  return <li><Link className="read-row" href={hrefTo('news', event.event_key)}>
    <strong>{event.headline || event.original}</strong>
    {event.reason && <p>{event.reason}</p>}
    <small><time>{shortTime(event.last_at)}</time>{event.publishers > 1 && <span>{event.publishers} 家媒体</span>}</small>
  </Link></li>
}
