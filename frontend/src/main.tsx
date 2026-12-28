import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import AdminApp from './app/AdminApp'
import { startTheme } from './shared/theme'
import { ErrorBoundary } from './shared/ui/ErrorBoundary'
import './styles.css'

const root = document.getElementById('app')
if (!root) throw new Error('Missing #app root element')

// A tab left open across a release asks for scripts that are gone; one reload brings the new ones.
window.addEventListener('vite:preloadError', (event) => {
  const last = Number(sessionStorage.getItem('eosPreloadError'))
  if (Date.now() - last < 60_000) return
  sessionStorage.setItem('eosPreloadError', String(Date.now()))
  event.preventDefault()
  window.location.reload()
})

startTheme()
createRoot(root).render(<StrictMode><ErrorBoundary page="console"><AdminApp /></ErrorBoundary></StrictMode>)
