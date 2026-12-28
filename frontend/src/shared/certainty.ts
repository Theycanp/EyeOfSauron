import { CircleCheck, CircleHelp, MessagesSquare } from 'lucide-react'
import type { Certainty } from './types'

/** How sure something is, in the words of the notifications. */
export const certainties: Record<Certainty, { text: string; icon: typeof CircleCheck }> = {
  confirmed: { text: '已经证实，不是传言', icon: CircleCheck },
  claimed: { text: '目前只有一方说法，还没有得到证实', icon: CircleHelp },
  disputed: { text: '各方说法不一，情况还不清楚', icon: MessagesSquare },
}
