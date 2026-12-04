import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import AppBoundary from './components/AppBoundary'
import './theme.css'
import { applyAppearance, loadAppearance } from './lib/appearance'
import { installBrowserShim } from './lib/browserShim'

// Before anything renders. Under Electron this returns immediately; it only
// does something when the renderer is opened in a browser, which is how the
// Docker `ui` service serves it.
installBrowserShim()

applyAppearance(loadAppearance())

// A file dropped anywhere in the window outside AI Chat's panel does nothing.
// Without this, Electron opened a dropped video in place of the whole app.
// Only preventDefault, never stopPropagation: the panel's own drop handler
// (AssistantPanel, React's listeners on the root) has already run by now,
// and what it took (defaultPrevented) is left as it said. Elsewhere the
// pointer shows that a drop does nothing.
for (const type of ['dragover', 'drop'] as const) {
  window.addEventListener(type, (e: DragEvent) => {
    if (e.defaultPrevented || !e.dataTransfer || !Array.from(e.dataTransfer.types).includes('Files')) return
    e.preventDefault()
    if (type === 'dragover') e.dataTransfer.dropEffect = 'none'
  })
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {/* Outside App on purpose: a crash in App's own render has to be caught
        too. A blank window is the one failure that tells nobody anything. */}
    <AppBoundary>
      <App />
    </AppBoundary>
  </React.StrictMode>
)
