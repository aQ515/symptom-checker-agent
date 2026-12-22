import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      '/chat': 'http://127.0.0.1:8002',
      '/api': 'http://127.0.0.1:8002',
      '/auth': 'http://127.0.0.1:8002',
      '/sessions': 'http://127.0.0.1:8002',
      '/history': 'http://127.0.0.1:8002'
    }
  },
  build: {
    outDir: 'dist',
    assetsDir: 'assets'
  }
})
