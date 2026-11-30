import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // the core checks Host and Origin; changeOrigin makes the proxied Host match it
    proxy: { '/api': { target: 'http://127.0.0.1:4700', changeOrigin: true } },
  },
  build: { outDir: 'dist', chunkSizeWarningLimit: 2500 },
  test: { environment: 'node', include: ['src/**/*.test.ts'] },
})
