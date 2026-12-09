import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5180,
    strictPort: true,
    proxy: {
      // SSE 必须关掉缓冲；Vite 默认会正常透传
      '/api': { target: 'http://127.0.0.1:8020', changeOrigin: true },
      '/images': { target: 'http://127.0.0.1:8020', changeOrigin: true },
    },
  },
})
