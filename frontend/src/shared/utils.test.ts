import { describe, expect, it } from 'vitest'
import type { Reminder } from './types'
import { reminderBucket } from './utils'

describe('reminderBucket', () => {
  it('does not classify a paused reminder as completed', () => {
    const reminder = { id: 'one', title: 'One', message: 'One', schedule_kind: 'daily', enabled: false, priority: 3 } satisfies Reminder
    expect(reminderBucket(reminder)).toBe('paused')
  })
})
