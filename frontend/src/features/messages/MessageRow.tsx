import type { Message } from '../../shared/types'
import { Link } from '../../shared/ui/Link'
import { shortTime } from '../../shared/time'
import { categoryLabel, deliveryNote, messageHref } from './messageModel'

export function MessageRow({ message, clock }: { message: Message; clock?: (epoch: number) => string }) {
  const note = deliveryNote(message.status)
  return <li><Link className="read-row" href={messageHref(message)}>
    <strong>{message.title}</strong>
    {message.message && message.message !== message.title && <p>{message.message}</p>}
    <small><time>{(clock || shortTime)(message.delivered_at || message.created_at)}</time><span>{categoryLabel(message.category)}</span>{note && <span className="status-pill warning">{note}</span>}</small>
  </Link></li>
}
