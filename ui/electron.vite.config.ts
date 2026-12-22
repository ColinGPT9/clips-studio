import { defineConfig } from 'electron-vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  // Playwright stays a package of its own (electron-builder ships it from
  // node_modules): it finds its own files beside it, and is loaded only when
  // Clipto Mining has something to do.
  main: { build: { rollupOptions: { external: ['playwright-core'] } } },
  preload: {},
  renderer: {
    plugins: [react(), tailwindcss()]
  }
})
