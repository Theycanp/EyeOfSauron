import { describe, expect, it } from 'vitest'
import { reminders } from '../testing/fixtures'
import { reminderBucket } from './utils'

describe('reminderBucket', () => {
  it('does not classify a paused reminder as completed', () => {
    const [reminder] = reminders(1_798_000_000)
    expect(reminderBucket({ ...reminder!, enabled: false })).toBe('paused')
  })
})
