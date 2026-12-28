import type { ReactNode } from 'react'
import { render } from '@testing-library/react'
import { vi } from 'vitest'
import type { AdminApi } from '../shared/api'
import { ConsoleContext, type Console } from '../shared/console'
import { ResourceCache } from '../shared/resource'

/** Renders a page inside a console whose server is `api`. */
export function renderPage(page: ReactNode, api: object, { canWrite = true, confirm = true }: { canWrite?: boolean; confirm?: boolean } = {}) {
  const console: Console = {
    api: api as AdminApi, cache: new ResourceCache(), userId: 1, can: () => canWrite, notify: vi.fn(), confirm: vi.fn().mockResolvedValue(confirm), signOut: vi.fn(), setUnsaved: vi.fn(),
  }
  const within = (content: ReactNode) => <ConsoleContext value={console}>{content}</ConsoleContext>
  const view = render(within(page))
  return { ...view, console, show: (next: ReactNode) => view.rerender(within(next)) }
}
