import { Component, type ReactNode } from 'react'
import { CircleAlert, RefreshCw } from 'lucide-react'

/** Keeps one broken page from taking the whole console with it. */
export class ErrorBoundary extends Component<{ page: string; children: ReactNode }, { failed: boolean }> {
  override state = { failed: false }

  static getDerivedStateFromError() { return { failed: true } }

  override componentDidUpdate(before: { page: string }) {
    if (this.state.failed && before.page !== this.props.page) this.setState({ failed: false })
  }

  override render() {
    if (!this.state.failed) return this.props.children
    return <section className="empty-state" role="alert"><div className="empty-icon"><CircleAlert size={29} /></div><h3>这一页没能显示出来</h3>
      <p>收到的内容和这个版本对不上，重新载入通常就好了。其他页面不受影响。</p>
      <button className="button primary" onClick={() => window.location.reload()}><RefreshCw size={17} />重新载入</button></section>
  }
}
