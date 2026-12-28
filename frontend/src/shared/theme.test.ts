import { afterEach, describe, expect, it } from 'vitest'
import { chooseTheme, startTheme } from './theme'

afterEach(() => { localStorage.clear(); delete document.documentElement.dataset.theme })

describe('theme', () => {
  it('follows the system until one is chosen, whatever the former console stored', () => {
    localStorage.setItem('eosTheme', 'light')
    startTheme()
    expect(document.documentElement).not.toHaveAttribute('data-theme')
    chooseTheme('dark')
    startTheme()
    expect(document.documentElement).toHaveAttribute('data-theme', 'dark')
    chooseTheme('system')
    expect(document.documentElement).not.toHaveAttribute('data-theme')
    expect(localStorage).toHaveLength(0)
  })
})
