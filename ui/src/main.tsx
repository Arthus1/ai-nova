import '@fontsource-variable/atkinson-hyperlegible-mono'
import '@fontsource-variable/atkinson-hyperlegible-next'
import '@fontsource-variable/bricolage-grotesque'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import { watchSession } from './lib/session'
import { applyTheme, loadPrefs, themeById } from './lib/themes'
import './styles/tokens.css'
import './styles/app.css'

// the chosen theme is on before the first paint, so there is no flash of the default
applyTheme(themeById(loadPrefs().theme))
watchSession()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
