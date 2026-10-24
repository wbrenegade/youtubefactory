import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    // Two entries: index.html = the LOCAL desktop Control Center (unchanged); saas.html = the hosted SaaS app (Phase 16).
    rollupOptions: { input: { main: 'index.html', saas: 'saas.html' } },
  },
  server: {
    proxy: { '/api': 'http://127.0.0.1:8765' },
  },
})
